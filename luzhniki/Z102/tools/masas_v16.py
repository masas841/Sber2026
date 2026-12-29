"""Windows entry point inside the extracted Z102-v16-MASAS package."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parent
HOST = "omelchak-vps"
FILES = ("control.py", "remote_ui.py", "console.html", "public.pem", "manifest.json", "show_v16.py")


def verify(root):
    for folder, names in ((root / "show", FILES), (root / "OTA", ("firmware.bin", "manifest.json"))):
        actual = "".join(hashlib.sha256((folder / name).read_bytes()).hexdigest() + "  " + name + "\n"
                         for name in sorted(names))
        if (folder / "SHA256SUMS").read_text(encoding="ascii") != actual:
            raise ValueError(f"Checksum mismatch in {folder.name}")
    manifest = (root / "OTA/manifest.json").read_bytes()
    data = json.loads(manifest)
    image = (root / "OTA/firmware.bin").read_bytes()
    if (manifest != (root / "show/manifest.json").read_bytes() or data.get("build") != 16
            or data.get("size") != len(image) or data.get("sha256") != hashlib.sha256(image).hexdigest()
            or (root / "show/public.pem").read_bytes() not in image
            or b"OMZ102-FW/0000000016/432b235785adc51d" not in image):
        raise ValueError("Invalid OTA package")
    print("Z102 v16 OK", data["sha256"], flush=True)


def run(action, root):
    verify(root)
    if action == "verify":
        return
    if action not in ("check", "install-show"):
        raise ValueError("Unknown action")
    stage = subprocess.check_output(["ssh", HOST, "umask 077 && mktemp -d /tmp/omz102-v16.XXXXXXXX"],
                                    text=True).strip()
    if not re.fullmatch(r"/tmp/omz102-v16\.[a-zA-Z0-9]{8}", stage):
        raise ValueError("Unexpected staging directory")
    print("Staging", stage, flush=True)
    subprocess.run(["scp", *FILES, "SHA256SUMS", HOST + ":" + stage + "/"], cwd=root / "show", check=True)
    python = "/opt/omstudio-z102/venv/bin/python -I -B " + stage + "/show_v16.py " + action
    command = (f"cd {stage} && sha256sum -c SHA256SUMS && "
               f"if test $(id -u) = 0; then {python}; else sudo {python}; fi")
    subprocess.run(["ssh", "-t", HOST, command], check=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("action", choices=("verify", "check", "install-show"), nargs="?", default="verify")
    run(cli.parse_args().action, ROOT)
