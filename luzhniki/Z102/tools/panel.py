"""Локальный пульт одной точки Z102. Запускайте в окружении server/cli.py."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "server" / "cli.py"
FIELDS = {"scene": "Сцена", "dimmer": "Яркость", "zoom": "Зум", "focus": "Фокус"}
SOURCES = {"qr": "QR", "sensor": "Контакт IO13", "camera": "Камера (сеть или реле)", "all": "Все"}
DESCRIPTIONS = {
    "qr": "Только открытие ссылки из QR-кода.",
    "sensor": "Только замыкание контакта IO13.",
    "camera": "Сетевое событие и импульс реле на IO13 учитываются как события камеры.",
    "all": "QR, контакт IO13 и камера с общей паузой.\nIO13 учитывается как датчик, сеть — как камера.",
}
ERRORS = {
    "offline": "Контроллер не в сети.",
    "busy": "Контроллер занят. Дождитесь завершения операции.",
    "awaiting_status": "Сервер ожидает новый статус платы.",
    "no_ack": "Нет подтверждения. Проверьте состояние перед повтором.",
    "disconnected": "Соединение с контроллером прервано.",
    "invalid_command_or_signature": "Сервер отклонил параметры или подпись прошивки.",
    "build_not_newer": "Выберите сборку новее установленной.",
    "bad_offset": "Передача прервана из-за ошибки смещения.",
    "missing_state": "Плата не сообщила новые значения каналов.",
    "bad_ack": "Ответ контроллера не распознан.",
    "wrong_mode": "Источник отключён в текущем режиме.",
    "cooldown": "Ещё действует пауза между срабатываниями.",
    "unsupported": "Эта прошивка не поддерживает выбор источника. Доступен QR.",
}
GREEN, INK, SOFT, AMBER, RED = "#006c52", "#112e32", "#496665", "#935300", "#a02e24"


def invoke(env, op, *args):
    """CLI output can contain private information. Only pass known errors to the UI."""
    try:
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), "--env", str(env), op, *map(str, args)],
            cwd=CLI.parent, shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            timeout=1830 if op == "ota" else 15,
        )
        data = json.loads(result.stdout)
        if isinstance(data, dict):
            if result.returncode == 0:
                if op == "status" and type(data.get("online")) is bool:
                    return data, ""
                if op != "status" and data.get("ok") is True:
                    return data, ""
            code = data.get("error") or data.get("reason")
            return {}, ERRORS.get(code, "Команда отклонена.") if isinstance(code, str) else "Нет подтверждения команды."
    except subprocess.TimeoutExpired:
        return {}, "Истекло время ожидания. Проверьте состояние."
    except (OSError, ValueError, RecursionError):
        pass
    return {}, "Нет ответа CLI. Проверьте сервер, файл настроек и окружение Python."


def check_package(manifest, binary):
    # Signature verification is performed by the server.
    with manifest.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError
    meta = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(meta, dict) or set(meta) != {"build", "size", "sha256", "signature"}:
        raise ValueError
    build, size = meta["build"], meta["size"]
    if (type(build) is not int or not 1 <= build <= 2147483647 or
            type(size) is not int or not 0 < size <= 1966080):
        raise ValueError
    with binary.open("rb") as stream:
        image = stream.read(size + 1)
    if len(image) != size or hashlib.sha256(image).hexdigest() != meta["sha256"]:
        raise ValueError
    return build, size


class Panel:
    def __init__(self, root, env):
        self.root, self.env = root, env
        self.events = queue.Queue()
        self.pending_op = ""
        self.target = None
        self.polling = False
        self.next_poll = self.generation = 0
        self.ready = False
        self.build = None
        self.active_mode = self.last_mode = self.selected = None
        self.actions, self.inputs, self.live = [], {}, {}
        self.files = {}
        root.title("OMStudio  ·  Пульт Z102")
        root.configure(bg="#edf3f1")
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 10), padding=(10, 6),
                        foreground=INK, background="#e4efea", borderwidth=0)
        style.map("TButton", background=[("active", "#c5e1d6")],
                  foreground=[("disabled", "#728889")])
        style.configure("Go.TButton", foreground="white", background=GREEN)
        style.map("Go.TButton", background=[("disabled", "#d9e5e2"), ("active", "#005844")],
                  foreground=[("disabled", "#526866")])
        style.configure("TEntry", padding=6, fieldbackground="#f8fbfa")
        top = tk.Frame(root, bg=INK, padx=24, pady=10)
        top.pack(fill="x")
        self.label(top, "Z102   /   Пульт проекции", 16, "white", True).pack(side="left")
        self.status = self.label(top, "Подключение…", 11, "#aeefce", True)
        self.status.pack(side="right")
        self.stats = tk.Label(root, bg="#edf3f1", fg=SOFT, font=("Segoe UI", 10), anchor="w")
        self.stats.pack(fill="x", padx=24, pady=7)

        modes = self.card("Автоматическая смена")
        self.mode_now = self.label(modes, "Ожидаем статус", 10, GREEN, True)
        self.mode_now.grid(row=0, column=0, columnspan=4, sticky="e", pady=(0, 5))
        line = tk.Frame(modes, bg="white")
        line.grid(row=1, column=0, columnspan=4, sticky="ew")
        self.sources = {}
        for key, name in SOURCES.items():
            btn = self.button(line, name, lambda item=key: self.select_mode(item), lock=False)
            btn.pack(side="left", padx=(0, 4))
            self.sources[key] = btn
        self.save = self.button(line, "Сохранить", self.save_mode, True, lock=False)
        self.save.pack(side="right")
        self.pause = tk.StringVar()
        self.delay = ttk.Entry(line, width=7, font=("Segoe UI", 10), textvariable=self.pause)
        self.delay.pack(side="right", padx=(6, 12))
        self.label(line, "Пауза, мс", 10, SOFT).pack(side="right", padx=(12, 0))
        self.trigger_stats = self.label(modes, "—", 10, SOFT)
        self.trigger_stats.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))

        control = self.card("Управление проекцией")
        for i, (key, name) in enumerate(FIELDS.items()):
            control.columnconfigure(i, weight=1, uniform="channel")
            box = tk.Frame(control, bg="white")
            box.grid(row=1, column=i, sticky="ew", padx=(0, 9), pady=3)
            self.label(box, name, 10, SOFT).pack(anchor="w")
            self.live[key] = self.label(box, "—", 17, GREEN, True)
            self.live[key].pack(anchor="w")
            self.inputs[key] = ttk.Entry(box, width=9, font=("Segoe UI", 11))
            self.inputs[key].pack(fill="x", pady=(5, 0))
        self.label(control, "Сцена 1–4, остальные каналы 0–255. Пустое поле сохраняет текущее значение.",
                   10, SOFT).grid(row=2, column=0, columnspan=4, sticky="w")
        self.button(control, "Применить", self.apply, True).grid(row=3, column=0, sticky="w", pady=(14, 0))
        ttk.Button(control, text="Очистить поля", command=self.clear).grid(row=3, column=1, sticky="w", pady=(14, 0))
        self.button(control, "Перезагрузить плату", self.reboot).grid(row=3, column=2, columnspan=2, sticky="e", pady=(14, 0))

        ota = self.card("Обновление прошивки")
        ota.columnconfigure(1, weight=1)
        for row, (title, ext) in enumerate((("Манифест", "json"), ("Прошивка", "bin")), 1):
            self.label(ota, title, 10, SOFT).grid(row=row, column=0, sticky="w", padx=(0, 14))
            self.files[ext] = tk.StringVar(value="Файл не выбран")
            ttk.Entry(ota, state="readonly", textvariable=self.files[ext], width=42).grid(
                row=row, column=1, sticky="ew", pady=4)
            self.button(ota, "Выбрать ." + ext, lambda kind=ext: self.pick(kind), lock=False).grid(
                row=row, column=2, padx=(10, 0), sticky="ew")
        self.button(ota, "Обновить плату", self.update, True).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.notice = tk.Label(root, bg="#edf3f1", fg=SOFT, font=("Segoe UI", 10),
                               justify="left", anchor="nw", wraplength=670, height=2)
        self.notice.pack(fill="x", padx=24, pady=(0, 6))
        self.enable()
        root.after(100, self.tick)

    @staticmethod
    def label(parent, text, size, color, bold=False):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=color, padx=0,
                        font=("Segoe UI", size, "bold" if bold else "normal"))

    def card(self, title):
        frame = tk.Frame(self.root, bg="white", padx=18, pady=9)
        frame.pack(fill="x", padx=18, pady=(0, 8))
        self.label(frame, title, 13, INK, True).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 5))
        return frame

    def button(self, parent, title, callback, primary=False, lock=True):
        button = ttk.Button(parent, text=title, command=callback, style="Go.TButton" if primary else "TButton")
        if lock:
            self.actions.append(button)
        return button

    def enable(self):
        allowed = self.ready and not self.pending_op and self.target is None
        for btn in self.actions:
            btn.state(["!disabled" if allowed else "disabled"])
        for widget in (*self.sources.values(), self.delay, self.save):
            widget.state(["!disabled" if allowed and self.active_mode else "disabled"])
        return allowed

    def select_mode(self, source):
        self.selected = source
        for key, button in self.sources.items():
            button.configure(style="Go.TButton" if key == source else "TButton")

    def report_mode(self, device):
        if not device:
            self.mode_now.configure(text="Нет данных")
            self.trigger_stats.configure(text="—")
            self.active_mode = None
            return
        if "mode" not in device:
            self.mode_now.configure(text="Только QR")
            self.trigger_stats.configure(text="Для выбора источника нужна прошивка v4.")
            if self.last_mode or self.selected != "qr":
                self.select_mode("qr")
                self.pause.set("")
            self.active_mode = self.last_mode = None
            return
        mode, pause = device["mode"], device.get("cooldown")
        if not (isinstance(mode, str) and mode in SOURCES and type(pause) is int and 1000 <= pause <= 60000):
            self.report_mode({})
            return
        # Follow a change made elsewhere only when the operator has no unsaved draft.
        new = (mode, str(pause))
        if self.last_mode != new and (not self.last_mode or (self.selected, self.pause.get()) == self.last_mode):
            self.select_mode(mode)
            self.pause.set(str(pause))
        self.active_mode = self.last_mode = new
        self.mode_now.configure(text=f"На плате   {SOURCES[mode]}   ·   {pause} мс")
        count, last, closed = device.get("triggers"), device.get("last"), device.get("input")
        count = count if type(count) is int and count >= 0 else "—"
        origin = "Камера" if last == "camera" else SOURCES[last] if last in ("qr", "sensor") else "—"
        contact = "замкнут" if closed is True else "разомкнут" if closed is False else "—"
        self.trigger_stats.configure(text=f"Успешных срабатываний  {count}     •     Последнее  {origin}"
                                          f"     •     IO13  {contact}")

    def save_mode(self):
        if not self.enable() or not self.active_mode:
            return
        value = self.pause.get().strip()
        if not (value.isascii() and value.isdecimal() and len(value) <= 5 and 1000 <= int(value) <= 60000):
            self.delay.focus_set()
            return self.note("Укажите паузу от 1000 до 60000 мс целым числом.", RED)
        source = self.selected
        self.confirm("mode", f"Сохранить режим на плате?\n\n{DESCRIPTIONS[source]}\nПауза {value} мс.",
                     ["--source", source, "--cooldown", value])

    def note(self, text, color=SOFT):
        self.notice.configure(text=text, fg=color)

    def clear(self):
        for entry in self.inputs.values():
            entry.delete(0, "end")

    def pick(self, ext):
        path = filedialog.askopenfilename(parent=self.root, initialdir=str(ROOT / "release"),
                                          filetypes=[("Файл " + ext.upper(), "*." + ext)])
        if path:
            self.files[ext].set(path)

    def apply(self):
        args, summary = [], []
        for key, entry in self.inputs.items():
            value = entry.get().strip()
            if not value:
                continue
            lo, hi = (1, 4) if key == "scene" else (0, 255)
            if not (value.isascii() and value.isdecimal() and len(value) <= 3 and lo <= int(value) <= hi):
                entry.focus_set()
                return self.note(f"{FIELDS[key]} — введите целое число от {lo} до {hi}.", RED)
            args.extend(["--" + key, str(int(value))])
            summary.append(f"{FIELDS[key]}  {value}")
        if not args:
            return self.note("Укажите хотя бы один параметр.", AMBER)
        self.confirm("set", "Применить новые параметры?\n\n" + "\n".join(summary), args)

    def reboot(self):
        self.confirm("reboot", "Перезагрузить контроллер?\nПроекция может кратковременно прерваться.", [])

    def update(self):
        if not self.enable():
            return
        paths = [Path(var.get()) for var in self.files.values()]
        if any(not path.is_absolute() for path in paths):
            return self.note("Выберите манифест и соответствующий файл прошивки.", AMBER)
        self.note("Проверяем размер и контрольную сумму…")
        self.pending_op = "check"
        self.enable()
        self.worker("check", paths)

    def confirm(self, op, question, args, build=None):
        if not self.enable() or not messagebox.askyesno("Z102 · Подтверждение", question,
                                                       parent=self.root, default="no"):
            return
        if (not self.enable() or (build is not None and build <= self.build)
                or (op == "mode" and not self.active_mode)):
            return self.note("Состояние платы изменилось. Проверьте статус.", AMBER)
        self.pending_op = op
        self.enable()
        self.note("Передаём прошивку. Не отключайте питание." if build else "Ожидаем ответ контроллера…")
        self.worker(op, args, build)

    def worker(self, op, args, build=None):
        generation = self.generation

        def run():
            try:
                if op == "check":
                    data, error = check_package(*args), ""
                else:
                    data, error = invoke(self.env, op, *args)
            except Exception:
                data, error = {}, ("Проверьте манифест, размер и SHA-256 файла." if op == "check"
                                   else "Не удалось выполнить команду.")
            self.events.put((op, generation, data, error, args, build))

        threading.Thread(target=run, daemon=True).start()

    def report(self, data, error):
        device = data.get("device") or {}
        if not isinstance(device, dict):
            device = {}
        self.build = device.get("build")
        online = data.get("online") is True
        pending = device.get("pending") is not False
        self.ready = False
        if error:
            status, color = "Сервер недоступен", "#ffbaae"
        elif not online:
            status, color = "Плата не в сети", "#ffbaae"
        elif data.get("busy"):
            status, color = "Плата занята", "#ffda8b"
        elif data.get("awaiting_refresh") or type(self.build) is not int:
            status, color = "Ожидаем статус", "#ffda8b"
        elif pending:
            status, color = "Проверка сборки", "#ffda8b"
        else:
            status, color = "Плата на связи", "#aeefce"
            self.ready = True
        self.status.configure(text=status, fg=color)
        self.report_mode(device if online and not error else {})
        for key, label in self.live.items():
            value = device.get(key)
            label.configure(text=value if online and type(value) is int else "—")
        build = self.build if online and type(self.build) is int else "—"
        counters = [data[k] if type(data.get(k)) is int else "—" for k in ("scans", "applied")]
        self.stats.configure(text=error or f"Сборка  {build}      •      QR отправлено  {counters[0]}      "
                             f"Подтверждено  {counters[1]}      •      Опрос  {time.strftime('%H:%M:%S')}")
        if self.target is not None:
            if self.ready and self.build == self.target:
                self.note(f"Сборка {self.target} подтверждена контроллером.", GREEN)
                self.target = None
            elif time.monotonic() > self.deadline:
                self.note(f"Сборка {self.target} не подтверждена. Проверьте состояние платы.", RED)
                self.target = None
        self.enable()

    def result(self, op, generation, data, error, args, build):
        if op == "status":
            self.polling = False
            if generation == self.generation:
                self.report(data, error)
                self.next_poll = time.monotonic() + (2 if self.target else 4)
            return
        self.pending_op = ""
        if op == "check":
            self.enable()
            if error:
                return self.note(error, RED)
            version, size = data
            if not self.ready or version <= self.build:
                return self.note("Нужны доступная плата и сборка новее установленной.", AMBER)
            self.note("")
            self.confirm("ota", f"Обновить плату со сборки {self.build} до {version}?\n"
                         f"Размер {size:,} байт. Плата перезапустится.".replace(",", " "), args, version)
            return
        # Ignore status polls started before this reply.
        self.generation += 1
        self.ready = False
        self.next_poll = 0
        if error:
            self.note(error, RED)
        elif op == "ota":
            self.target, self.deadline = build, time.monotonic() + 210
            self.note(f"Файл передан. Ждём перезапуск и подтверждение сборки {build}.", AMBER)
        elif op == "reboot":
            self.note("Перезагрузка принята. Дождитесь восстановления связи.")
        elif op == "mode":
            self.note("Плата подтвердила сохранение режима автоматической смены.", GREEN)
        else:
            self.note("Плата подтвердила параметры. Введённые значения сохранены в полях.", GREEN)
        self.enable()

    def tick(self):
        while not self.events.empty():
            self.result(*self.events.get_nowait())
        if not self.polling and time.monotonic() >= self.next_poll:
            self.polling = True
            self.worker("status", [])
        self.root.after(150, self.tick)

    def close(self):
        if self.pending_op or self.target is not None:
            if not messagebox.askyesno("Закрыть пульт?", "Операция ещё не подтверждена. Закрыть пульт?",
                                       parent=self.root, default="no"):
                return
        self.root.destroy()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Операторский пульт Z102")
    parser.add_argument("--env", type=Path, default=ROOT / "server" / ".env")
    config = parser.parse_args().env.resolve()
    root = tk.Tk()
    panel = Panel(root, config)
    root.mainloop()
