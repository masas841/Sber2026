"""Save local Wi-Fi access on the current Windows user's PC. No secrets on stdout."""
import argparse
import os
import re
import subprocess
from pathlib import Path
from serial import Serial
from usb import connect, request


def private_dir():
    if os.name != 'nt':
        raise SystemExit('Use Windows or request ZAP explicitly in a private USB console.')
    base = Path(os.environ["LOCALAPPDATA"]) / "OMStudio" / "Z102-Sber" / "private"
    base.mkdir(parents=True, exist_ok=True)
    if base.resolve() != base:
        raise SystemExit("Unexpected private folder path.")
    cmd = r"""
$ErrorActionPreference='Stop'
$dir = $env:Z102_DEST
$uid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$system=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$acl=[Security.AccessControl.DirectorySecurity]::new()
$acl.SetOwner($uid)
$acl.SetAccessRuleProtection($true,$false)
foreach ($id in @($uid,$system)) {
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($id,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
}
$d=[IO.DirectoryInfo]::new($dir)
$d.SetAccessControl($acl)
$a=$d.GetAccessControl()
if(!$a.AreAccessRulesProtected -or $a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]).Count -ne 2){throw 'Private folder required'}
"""
    subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",cmd],
                   env={**os.environ,"Z102_DEST":str(base)},check=True)
    return base


def main():
    parser = argparse.ArgumentParser(description="Сохранить данные входа для этой платы в личной папке Windows")
    parser.add_argument("--port", required=True)
    args = parser.parse_args()
    base = private_dir()
    with Serial(args.port,115200,timeout=0.5,write_timeout=3) as u:
        s = connect(u)
        if s["build"] < 5 or not s.get("ap") or not s.get("web") or s.get("trial"):
            raise SystemExit("Локальная панель не готова.")
        answer = request(u,"ZAP","ZAP")
    m = re.fullmatch(r"OMStudio-Z102 ([A-HJ-NP-Z2-9]{20}) ([0-9]{8})",answer)
    if not m:
        raise SystemExit("Нет данных входа.")
    value = ("OMStudio · Z102 · локальная панель\n\n"
             "Сеть Wi-Fi    OMStudio-Z102\n"
             f"Пароль сети   {m.group(1)}\n"
             "Адрес         http://192.168.4.1/\n"
             f"PIN панели    {m.group(2)}\n\n"
             "При запросе телефона оставайтесь в сети без интернета.\n"
             "Пароль и PIN действуют только для этой платы. Не передавайте их посетителям.\n")
    for n in range(100):
        p = base/("Z102-access"+(f"-{n}" if n else "")+".txt")
        if p.exists():
            if p.resolve()!=p or not p.is_file():
                raise SystemExit("Unexpected access file.")
            if p.read_text(encoding="utf-8-sig")==value:
                break
        else:
            with p.open('x',encoding="utf-8-sig") as file:
                file.write(value)
            break
    else:
        raise SystemExit("Use a new private directory.")
    print(p)


if __name__=="__main__":
    main()
