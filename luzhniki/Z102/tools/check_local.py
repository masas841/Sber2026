"""Run local checks from a fresh extraction. No serial port or site access."""
import importlib.util
import subprocess
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
def run(name, folder, *args):
    print(f"\n--- {name} ---", flush=True)
    subprocess.run([sys.executable, "-X", "utf8", "-B", *args], check=True, cwd=folder)

if __name__ == "__main__":
    print("OMStudio · Z102 · Проверка без подключения платы", flush=True)
    if sys.version_info < (3, 11) or any(importlib.util.find_spec(m) is None for m in
            ("aiohttp", "cryptography", "serial", "playwright", "tkinter")):
        sys.exit("Нужны Python 3.11+ с Tk и зависимости из requirements-test.txt. См. README.md.")
    try:
        run("Образы ESP32, подпись, настройки USB", ROOT, "tests/verify_release.py")
        run("Пульт оператора", ROOT, "tests/test_panel.py", "-v")
        run("Протокол сервера", ROOT/"server", "-W", "error", "-m", "unittest", "-v")
        run("Локальная панель, Chromium и имитатор HTTP", ROOT, "tests/test_web.py")
        run("Chromium, HTTPS и WSS, имитатор платы", ROOT, "tests/e2e.py")
        run("Удалённый пульт, журнал, имитатор v6 и v10", ROOT, "tests/remote_console.py")
    except subprocess.CalledProcessError:
        sys.exit("Проверка остановлена. Если не запускался Chromium, проверьте установку по README.md.")
    print("\nКомплект прошёл локальную проверку. Плата, конвертер и прожектор не подключались.")
