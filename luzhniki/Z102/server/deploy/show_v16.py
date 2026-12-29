"""Run in the existing show venv on the VPS. Never sends a device command."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

BASE = Path("/opt/omstudio-z102")
APP = BASE / "app"
ENV = Path("/etc/omstudio-z102/server.env")
KIT = Path(__file__).resolve().parent
SERVICE = "omstudio-z102.service"
OLD = {
    "control.py": "507db847fabd1d1287694d716a77f9a2ca39b617a21f43c87f495f90994111dd",
    "remote_ui.py": "9797370087aba654153b3c12e61bc737da3170cf209d032b700f3e447330c090",
    "console.html": "3aa4763dacf0d611c4ebb3a3e1fec2dfafc87767198a801edf1924208a66040a",
    "public.pem": "448cf320088c644e0303e4dd0cef5055748b37c1be49fe1f2e96b78244a89993",
}
PUBLIC = "432b235785adc51dc62c8400d2c326b4e9fc5191e4cb2453e140091961a284c7"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_local(port, path, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        headers = {"Authorization": "Bearer " + token} if token else {}
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        require(response.status == 200, f"{path} HTTP {response.status}")
        return response.read()
    finally:
        conn.close()


def status(cfg):
    report = json.loads(read_local(cfg.admin_port, "/admin/status", cfg.admin_token))
    d = report.get("device") or {}
    print("online", report.get("online"), "build", d.get("build"), "pending", d.get("pending"),
          "DMX", d.get("frames"), "UART", d.get("radar", {}).get("wireFrames"))
    require(report.get("online") and not report.get("busy") and not report.get("awaiting_refresh")
            and d.get("build") in (15, 16) and d.get("pending") is False and not d.get("whiteSec"),
            "Z102 is offline, busy, in trial or running an unexpected build")
    return d


def prepare(key_path, kit):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    pem = (kit / "public.pem").read_bytes()
    require(hashlib.sha256(pem).hexdigest() == PUBLIC, "Unexpected replacement key")
    meta = json.loads((kit / "manifest.json").read_bytes())
    require(meta["build"] == 16 and 0 < meta["size"] <= 0x1e0000, "Expected the v16 manifest")
    payload = f"OMZ102:1:16:{meta['size']}:{meta['sha256']}".encode("ascii")
    serialization.load_pem_public_key(pem).verify(bytes.fromhex(meta["signature"]), payload,
                                                  ec.ECDSA(hashes.SHA256()))
    require(not key_path.is_symlink(), "Check the OTA key symlink manually")
    key_path = key_path.resolve(strict=True)
    require(key_path.is_relative_to(ENV.parent) or key_path.is_relative_to(BASE),
            "Check the OTA key location manually")
    changes = {}
    for name, expected in OLD.items():
        target = key_path if name == "public.pem" else APP / name
        require(target.is_file() and not target.is_symlink() and target.stat().st_nlink == 1,
                f"Check target {target}")
        old = target.read_bytes()
        new = (kit / name).read_bytes()
        if name.endswith(".py"):
            compile(new, name, "exec")
        if name == "console.html":
            require(b'id="whitePanel"' in new and b'@NONCE@' in new, "Wrong console")
        digest = hashlib.sha256(old.replace(b"\r\n", b"\n")).hexdigest()
        print(target, digest[:16], "unchanged" if old == new else "replace")
        if old == new:
            continue
        require(digest == expected or (name == "public.pem" and digest == PUBLIC),
                f"Unexpected installed file {target}. Compare it manually before proceeding.")
        changes[target] = (old, new)
    return changes


def replace(target, data):
    attrs = target.stat()
    fd, path = tempfile.mkstemp(dir=target.parent, prefix=".z102-v16-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fchown(fd, attrs.st_uid, attrs.st_gid)
            os.fchmod(fd, stat.S_IMODE(attrs.st_mode))
            os.fsync(fd)
        os.replace(path, target)
    finally:
        Path(path).unlink(missing_ok=True)


def restart():
    subprocess.run(["systemctl", "restart", SERVICE], timeout=40, check=True)


def ready(port):
    for _ in range(20):
        try:
            if (json.loads(read_local(port, "/health")).get("ok") and
                    b'id="whitePanel"' in read_local(port, "/z102/")):
                return
        except (OSError, RuntimeError, http.client.HTTPException):
            pass
        time.sleep(1)
    raise RuntimeError("Updated service did not pass health and console checks")


def install(changes, port):
    if not changes:
        ready(port)
        print("Already installed. No restart.")
        return
    backup = Path(tempfile.mkdtemp(prefix="before-show-v16-", dir=BASE))
    print("Backup", backup, flush=True)
    paths = {}
    for target, (old, _) in changes.items():
        require(target.read_bytes() == old, f"Changed since check: {target}")
        name = target.name if target in (APP / "control.py", APP / "remote_ui.py", APP / "console.html") else "public.pem"
        paths[name] = str(target)
        (backup / name).write_bytes(old)
    (backup / "paths.json").write_text(json.dumps(paths, indent=2), encoding="utf-8")
    written = []
    try:
        for target, (_, data) in changes.items():
            replace(target, data)
            written.append(target)
        restart()
        ready(port)
    except BaseException:
        print("Restoring previous show files", flush=True)
        for target in reversed(written):
            replace(target, changes[target][0])
        if written:
            restart()
        raise
    print("Show updated. Wait for WSS, sign in again and check v15 before OTA.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "install-show"))
    args = parser.parse_args()
    sys.path.insert(0, str(APP))
    from config import Config, read_env
    cfg = Config.load(ENV)
    require(cfg.origin == "https://show.omelchak.com" and cfg.console_token,
            "Unexpected service origin or console disabled")
    require(json.loads(read_local(cfg.port, "/health")).get("ok"), "Service not healthy")
    key_path = ENV.parent / read_env(ENV)["OTA_PUBLIC_KEY"]
    changes = prepare(key_path, KIT)
    device = status(cfg)
    if args.action == "install-show":
        require(os.geteuid() == 0, "Run install-show as root")
        require(device["build"] == 15 or not changes, "Recheck the deployed build")
        install(changes, cfg.port)
    else:
        print("Check only. No files or device settings changed.")


if __name__ == "__main__":
    main()
