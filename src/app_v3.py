"""Локальная панель просмотра. Анализ выполняется вне потока Tk."""

import argparse
import sys
from collections import deque
from dataclasses import dataclass
import queue
import sqlite3
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from journal import DEFAULT_DB, EVENTS, MARKS, Journal
from views import (ACCENT, BG, COLORS, DARK, INK, LINE, MINT, MODES, MUTED, NAV,
                   PEACH, RED, STEEL, WHITE, Timeline, Trends, button, font,
                   image_for, label, set_style, stamp, status, table)
from views_pages import NAVIGATION, show_page

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "input/video/URFD/demo/fall-01.mp4"
SCHEME = "Схема движения"


@dataclass(frozen=True)
class Webcam:
    index: int

    @property
    def name(self):
        return f"Веб-камера № {self.index}"


def worker(source, out, stop):
    def send(item):
        while not stop.is_set():
            try:
                out.put(item, timeout=.1)
                return
            except queue.Full:
                pass

    try:
        from pipeline import analyze, demo
        if isinstance(source, Webcam):
            from camera import live
            stream = live(source.index, stop)
        else:
            stream = demo() if source is None else analyze(source)
        for item in stream:
            if stop.is_set():
                return
            send(item)
        send(None)
    except Exception as exc:
        send(exc)
    finally:
        if "stream" in locals() and hasattr(stream, "close"):
            stream.close()


class App:
    def __init__(self, window, db, check=False, camera_index=0):
        self.window, self.db, self.check = window, db, check
        self.source = self.run_id = self.selected = None
        self.frame = self.pending = self.stop = self.stream = None
        self.paused = False
        self.count = 0
        self.exit_code = 0
        self.camera_index = tk.StringVar(window, str(camera_index))
        self.source_mode = tk.StringVar(window, "Видеофайл")
        self.device_list = queue.SimpleQueue()
        self.camera_thread = None
        self.fps_clock = deque(maxlen=50)
        self.request = 0
        self.last_item = self.page = self.controller = None
        self.display = tk.StringVar(window, MODES[0])
        self.known = 0
        self.last_rows = None
        self.last_update = 0
        window.title("FallGuard • контроль падений")
        icon=Path(__file__).resolve().parents[1]/"assets/brand/light.ico"
        if sys.platform=="win32" and icon.is_file():
            try:
                window.iconbitmap(str(icon))
            except tk.TclError:
                pass
        window.configure(bg=BG)
        window.minsize(1100, 575)
        w = min(1360, window.winfo_screenwidth() - 34)
        h = min(820, window.winfo_screenheight() - 90)
        window.geometry(f"{w}x{h}+8+5")
        window.protocol("WM_DELETE_WINDOW", self.close)
        set_style()
        self._layout()
        self._refresh_journal()
        self.poll_id = window.after(10, self.poll)

    def _layout(self):
        rail = tk.Frame(self.window, bg=NAV, width=188)
        rail.pack(fill="y", side="left")
        rail.pack_propagate(False)
        brand = tk.Frame(rail, bg=NAV)
        brand.pack(fill="x", padx=13, pady=(18, 19))
        icon = tk.Canvas(brand, width=34, height=34, bg=NAV, highlightthickness=0)
        icon.pack(side="left")
        icon.create_polygon(17, 1, 31, 6, 30, 20, 25, 27, 17, 33, 9, 27, 4, 20, 3, 6, fill=MINT)
        icon.create_line(8, 17, 14, 17, 17, 10, 20, 22, 23, 16, 27, 16, fill=NAV, width=2)
        label(brand, "FallGuard", 23, WHITE, True).pack(side="left", padx=8)
        self.nav = []
        for i, text in enumerate(NAVIGATION):
            b = button(rail, text, lambda k=i: self.navigate(k), NAV, "#c8d6e8")
            b.configure(anchor="w", padx=9, pady=8)
            b.pack(fill="x", padx=8, pady=1)
            self.nav.append(b)
        for i, name in enumerate(("Telegram", "Веб-камера")):
            value = label(rail, "Имитация" if i == 0 else "Выключена", 14, MINT, True,
                          wraplength=159, justify="left")
            value.pack(side="bottom", fill="x", padx=15, pady=(0, 14))
            label(rail, name, 12, "#a9bdd4").pack(side="bottom", fill="x", padx=15)
            if not i:
                self.telegram_state = value
            else:
                self.camera_state = value
        self.global_state = label(rail, "", 13, "#ffb5a3", True, wraplength=159, justify="left")
        self.global_state.pack(side="bottom", fill="x", padx=15, pady=(0, 11))

        self.main = tk.Frame(self.window, bg=BG)
        self.main.pack(fill="both", expand=True)
        self.monitor = tk.Frame(self.main, bg=BG)
        bar = tk.Frame(self.monitor, bg=WHITE, padx=16, pady=12)
        bar.pack(fill="x")
        label(bar, "Мониторинг", 22, bold=True).pack(side="left", padx=(0, 15))
        self.source_bar(bar)
        main = tk.Frame(self.monitor, bg=BG)
        main.pack(fill="both", expand=True, padx=14, pady=14)
        panel = tk.Frame(main, bg=WHITE, width=355)
        panel.pack(side="right", fill="y", padx=(14, 0))
        panel.pack_propagate(False)
        self._panel(panel)
        view = tk.Frame(main, bg=DARK)
        view.pack(fill="both", expand=True)
        top = tk.Frame(view, bg=STEEL, padx=14, pady=8)
        top.pack(fill="x")
        self.clock = label(top, "—", 17, MINT, True)
        self.clock.pack(side="right")
        self.source_label = label(top, "Просмотр записи", 15, WHITE, True)
        self.source_label.pack(side="left", fill="x", expand=True)
        self.timeline = Timeline(view)
        controls = tk.Frame(view, bg=STEEL, padx=10, pady=8)
        controls.pack(side="bottom", fill="x")
        self.toggle = button(controls, "Пауза", self.pause, "#2a405a", WHITE)
        self.toggle.configure(state="disabled", width=10)
        self.toggle.pack(side="left")
        self.replay = button(controls, "Сначала", lambda: self.start(self.source), "#2a405a", WHITE)
        self.replay.configure(state="disabled")
        self.replay.pack(side="left", padx=7)
        self.mode_selector = ttk.Combobox(controls, values=MODES, textvariable=self.display,
                                          state="readonly", width=16, font=font(13))
        self.mode_selector.pack(side="right")
        self.mode_selector.bind("<<ComboboxSelected>>", lambda _: self.render_image())
        self.progress = label(controls, "Нет источника", 13, "#dce7f3")
        self.progress.pack(side="right", padx=12)
        self.canvas = tk.Canvas(view, highlightthickness=0, bg=DARK)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<Button-1>", lambda _: self.pause() if self.stream is not None
                         else self.choose() if self.source_mode.get() == "Видеофайл" else None)
        self.hint = "Выберите видео для анализа"
        self.navigate(0)

    def navigate(self, index):
        for i, b in enumerate(self.nav):
            b.configure(bg="#214353" if i == index else NAV,
                        fg=MINT if i == index else "#d7e3ef")
        if self.page:
            self.page.destroy()
            self.page = self.controller = None
        if not index:
            self.monitor.pack(fill="both", expand=True)
            return
        self.monitor.pack_forget()
        self.page = tk.Frame(self.main, bg=BG, padx=23, pady=21)
        self.page.pack(fill="both", expand=True)
        self.controller = show_page(self, self.page, index)

    def telegram(self):
        from telegram_setup import telegram_setup
        if getattr(self, "wizard", None) and self.wizard.winfo_exists():
            self.wizard.lift()
        else:
            self.wizard = telegram_setup(self.window, self.db)

    def prepare_camera(self):
        self.navigate(0)
        self.select_mode("Веб-камера")

    def source_bar(self, bar):
        widget = ttk.Combobox(bar, textvariable=self.source_mode, state="readonly",
                              values=["Видеофайл", "Веб-камера"], width=13, font=font(14, True))
        widget.pack(side="left", padx=6)
        widget.bind("<<ComboboxSelected>>", lambda _: self.select_mode(self.source_mode.get()))
        self.files = tk.Frame(bar, bg=bar["bg"])
        self.files.pack(side="right")
        button(self.files, "Открыть видео", self.choose, ACCENT, WHITE).pack(side="right")
        self.examples = ttk.Combobox(self.files, state="readonly", width=23, font=font(14),
                                     values=["adl-01   •   Быт", "fall-01   •   Падение",
                                             "fall-12   •   Разбор", "fall-14   •   Разбор"])
        self.examples.current(1)
        self.examples.pack(side="left")
        button(self.files, "Показать", self.example).pack(side="left", padx=(5, 10))
        button(self.files, "Схема движения", lambda: self.start(None)).pack(side="left", padx=(0, 9))
        self.camera_controls = cam = tk.Frame(bar, bg=bar["bg"])
        label(cam, "Индекс").pack(side="left", padx=6)
        self.spin = tk.Spinbox(cam, from_=0, to=99, width=3, textvariable=self.camera_index,
                               font=font(15), bd=1)
        self.spin.pack(side="left")
        self.refresh = button(cam, "Обновить", self.refresh_devices)
        self.refresh.pack(side="left", padx=6)
        self.begin = button(cam, "Запустить", self.connect, ACCENT, WHITE)
        self.begin.pack(side="left")
        self.halt = button(cam, "Стоп", self.stop_camera, PEACH, RED)
        self.halt.pack(side="left", padx=6)
        self.halt.configure(state="disabled")
        self.reconnect = button(cam, "Переподключить", self.connect)
        self.reconnect.pack(side="left")

    def select_mode(self, mode):
        self.source_mode.set(mode)
        self.stop_camera()
        if mode == "Веб-камера":
            self.display.set(MODES[0])
            self.files.pack_forget()
            self.camera_controls.pack(side="right")
        else:
            self.camera_controls.pack_forget()
            self.files.pack(side="right")

    def refresh_devices(self):
        self.refresh.configure(state="disabled")
        def find():
            try:
                from camera import devices
                names = devices()
            except Exception:
                names = []
            self.device_list.put(names)
        threading.Thread(target=find, daemon=True).start()

    def connect(self):
        try:
            index = int(self.camera_index.get())
            if not 0 <= index <= 99:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Проверьте индекс", "Введите номер от 0 до 99.")
            return
        self.stop_camera()
        request = self.request
        def when_free():
            if self.request != request:
                return
            if self.camera_thread and self.camera_thread.is_alive():
                self.halt.configure(state="normal")
                self.camera_state.configure(text="Переподключение", fg="#ffbe74")
                self.window.after(65, when_free)
                return
            self.start(Webcam(index))
        when_free()

    def stop_camera(self):
        self.request += 1
        if self.stop is not None:
            self.stop.set()
        self.stream = self.pending = self.frame = self.source = None
        self.halt.configure(state="disabled")
        self.begin.configure(state="normal")
        self.toggle.configure(state="disabled", text="Пауза")
        self.replay.configure(state="disabled")
        self.hint = ("Нажмите «Запустить» для доступа к камере" if
                     self.source_mode.get() == "Веб-камера" else "Выберите видео для анализа")
        self.camera_state.configure(text="Выключена", fg=MINT)
        self.source_label.configure(text="Камера выключена" if self.source_mode.get()=="Веб-камера"
                                    else "Просмотр записи", fg=WHITE)
        self.clock.configure(text="—")
        self.progress.configure(text="Нет потока")
        self.state.configure(text="Нет наблюдения", bg=BG, fg=MUTED)
        self.clear_metrics()
        self.draw()

    def clear_metrics(self):
        self.last_item = self.photo = None
        self.known = 0
        self.trends.reset()
        self.timeline.reset()
        self.pose_rate.configure(text="Доступность позы  —")

    def _panel(self, panel):
        head = tk.Frame(panel, bg=WHITE, padx=14, pady=10)
        head.pack(fill="x")
        self.pose_rate = label(head, "Доступность позы  —", 13, MUTED)
        self.pose_rate.pack(fill="x", pady=(1, 6))
        self.state = label(head, "Нет наблюдения", 18, MUTED, True)
        self.state.configure(bg=BG, padx=11, pady=8)
        self.state.pack(fill="x")
        self.trends = Trends(head)
        label(head, "Последние 5 с   •   L — длина торса", 12, MUTED).pack(fill="x")
        tk.Frame(panel, bg=LINE, height=1).pack(fill="x")
        body = tk.Frame(panel, bg=WHITE, padx=14, pady=11)
        body.pack(fill="both", expand=True)
        self.history_button = button(body, "История", self.details)
        self.history_button.pack(side="top", anchor="e", pady=(0, 7))
        self.heading = label(body, "Происшествия", 17, bold=True)
        self.heading.place(x=0, y=5)
        actions = tk.Frame(body, bg=WHITE)
        actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.ack = button(actions, "Принять", lambda: self.mark("ack"), ACCENT, WHITE)
        self.ack.pack(side="left", fill="x", expand=True)
        self.reject = button(actions, "Ложная тревога", lambda: self.mark("false"), BG)
        self.reject.pack(side="right", fill="x", expand=True, padx=(8, 0))
        self.detail = label(body, "Пока нет записей", 14, MUTED, True)
        self.detail.pack(side="bottom", fill="x", pady=(7, 0))
        self.table = table(body, [("time", "Момент", 73), ("source", "Источник", 115),
                                  ("mark", "Решение", 104)], 3)
        self.table.bind("<<TreeviewSelect>>", self._selection)
        self.table.bind("<Double-1>", lambda _: self.details())

    def _refresh_journal(self, key=None):
        self.telegram_state.configure(text=self.db.service_status())
        if self.controller:
            self.controller.refresh()
        latest = self.db.entries()
        if latest == self.last_rows:
            return
        self.last_rows = latest
        self.rows = {r["id"]: r for r in latest}
        self.heading.configure(text=f"Происшествия   {len(self.rows)}")
        self.table.delete(*self.table.get_children())
        for idx, row in self.rows.items():
            name = row["source"]
            if len(name) > 16:
                name = name[:14] + "…"
            self.table.insert("", "end", iid=str(idx), values=(
                stamp(row["first_ms"]), name, MARKS.get(row["mark"], "Ожидается")))
        if latest:
            idx = str(key if key in self.rows else latest[0]["id"])
            self.table.selection_set(idx)
            self.table.see(idx)
        active = next((r for r in latest if not r["mark"]), None)
        self.global_state.configure(text=f"Ожидает решения\nПроисшествие № {active['id']}" if active else "")
        self._selection()

    def _selection(self, _event=None):
        selected = self.table.selection()
        self.selected = int(selected[0]) if selected else None
        row = self.rows.get(self.selected)
        self.history_button.configure(state="normal" if row else "disabled")
        self.ack.configure(state="normal" if row and row["mark"] != "ack" else "disabled")
        self.reject.configure(state="normal" if row and row["mark"] != "false" else "disabled")
        if row:
            text = f"№ {self.selected}   ·   {EVENTS[row['state']]}   ·   {stamp(row['last_ms'])}"
            self.detail.configure(text=text, fg=COLORS[row["state"]])
        else:
            self.detail.configure(text="Пока нет записей", fg=MUTED)

    def mark(self, code, key=None):
        key = key or self.selected
        if key is not None:
            try:
                self.db.mark(key, code)
                self._refresh_journal(key)
            except (sqlite3.Error, ValueError):
                messagebox.showerror("Нет записи", "Не удалось записать отметку. Проверьте доступ к журналу.")

    def details(self, key=None):
        key = key or self.selected
        if key is None:
            return
        row = self.rows[key]
        resume = self.stream is not None and not self.paused and not isinstance(self.source, Webcam)
        if resume:
            self.pause()
        dialog = tk.Toplevel(self.window, bg=WHITE, padx=20, pady=16)
        dialog.title("История инцидента")
        dialog.transient(self.window)
        label(dialog, f"Инцидент № {key}", 21, bold=True).pack(fill="x")
        label(dialog, row["source"], 16, ACCENT, True, wraplength=480).pack(fill="x", pady=(5, 0))
        label(dialog, f"Регистрация   {row['created'].replace('T', ' ')}", 13, MUTED).pack(fill="x")
        body = tk.Frame(dialog, bg=BG)
        body.pack(fill="both", expand=True, pady=14)
        log = tk.Text(body, height=9, width=58, font=font(15), bg=BG, fg=INK,
                      padx=12, pady=6, spacing1=5, spacing3=5, bd=0, wrap="word")
        scroll = ttk.Scrollbar(body, command=log.yview)
        log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        log.pack(fill="both", expand=True)
        for record in self.db.history(key):
            code = record["code"]
            if code in EVENTS:
                log.insert("end", f"{stamp(record['video_ms'])}    {EVENTS[code]}\n")
            else:
                local_time = record["created"][:19].replace("T", " ")
                via = "Telegram" if record["origin"] == "telegram" else "Оператор"
                log.insert("end", f"{local_time}    {via} • {MARKS[code]}\n")
        log.insert("end", "\nУведомления\n")
        for record in self.db.notifications(key):
            action = EVENTS.get(record["code"], "Тест связи")
            log.insert("end", f"{action}  •  {record['status']}  •  Попыток {record['attempts']}\n")
            if record["error"]:
                log.insert("end", f"{record['error']}\n")
        log.configure(state="disabled")
        label(dialog, "Детектор — время источника. Оператор — местное время.", 13, MUTED).pack(fill="x")

        def dismiss():
            dialog.destroy()
            if resume:
                self.pause()

        button(dialog, "Закрыть", dismiss, ACCENT, WHITE).pack(anchor="e", pady=(12, 0))
        dialog.protocol("WM_DELETE_WINDOW", dismiss)
        dialog.bind("<Escape>", lambda _: dismiss())
        dialog.update_idletasks()
        x = self.window.winfo_rootx() + (self.window.winfo_width() - dialog.winfo_reqwidth()) // 2
        y = self.window.winfo_rooty() + (self.window.winfo_height() - dialog.winfo_reqheight()) // 2
        dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
        dialog.grab_set()
        dialog.focus_set()

    def choose(self):
        name = filedialog.askopenfilename(title="Выберите локальный видеофайл",
                                          filetypes=[("Видео", "*.mp4 *.avi *.mov *.mkv *.m4v"),
                                                     ("Все файлы", "*.*")])
        if name:
            self.start(Path(name))

    def example(self):
        sample = SAMPLE.with_name(self.examples.get().split()[0]+".mp4")
        if not (sample.is_file() and sample.with_suffix(".csv").is_file()):
            messagebox.showinfo("Нет локального примера",
                                f"Подготовьте {sample.name} и {sample.stem}.csv по инструкции README. "
                                "Без видеозаписи доступна «Схема движения».")
            return
        self.start(sample)

    def start(self, source):
        camera = isinstance(source, Webcam)
        if not camera and self.source_mode.get() == "Веб-камера":
            self.select_mode("Видеофайл")
        if self.stop is not None:
            self.stop.set()
        self.source = source
        self.stop, self.stream = threading.Event(), queue.Queue(maxsize=1)
        self.pending = self.frame = self.epoch = None
        self.paused = self.alert = False
        self.count = 0
        self.fps_clock.clear()
        self.exit_code = 0
        self.hint = "Подготовка источника…"
        self.source_label.configure(text=(source.name if source else "Схема движения • синтетические координаты"), fg=WHITE)
        self.clock.configure(text="—")
        self.progress.configure(text="Загрузка…")
        self.toggle.configure(text="Пауза", state="disabled" if camera else "normal")
        self.replay.configure(state="disabled" if camera else "normal")
        self.halt.configure(state="normal" if camera else "disabled")
        self.begin.configure(state="disabled" if camera else "normal")
        self.state.configure(text="Ожидание кадра", bg=BG, fg=MUTED)
        self.clear_metrics()
        self.draw()
        try:
            self.run_id = self.db.start(source.name if camera else source or SCHEME,
                                        camera_index=source.index if camera else None)
        except sqlite3.Error:
            self.finish("Нет доступа к журналу. Проверьте права на запись.")
            return
        thread = threading.Thread(target=worker, args=(source, self.stream, self.stop))
        if camera:
            self.camera_thread = thread
            self.camera_state.configure(text="Подключение", fg="#ffbe74")
            self.source_label.configure(text=f"● Подключение • {source.name}", fg="#ffbe74")
        thread.start()

    def pause(self):
        if self.stream is None or isinstance(self.source, Webcam):
            return
        self.paused = not self.paused
        if self.paused:
            self.pause_at = time.monotonic()
        elif self.epoch is not None:
            self.epoch += time.monotonic() - self.pause_at
        self.toggle.configure(text="Продолжить" if self.paused else "Пауза")
        if not self.paused:
            self.fps_clock.clear()

    def poll(self):
        if time.monotonic()-self.last_update >= 1.25:
            self.last_update = time.monotonic()
            try:
                self._refresh_journal(self.selected)
            except sqlite3.Error:
                self.telegram_state.configure(text="Ошибка журнала")
        if not self.device_list.empty():
            names = self.device_list.get()
            self.refresh.configure(state="normal")
            if self.source_mode.get() == "Веб-камера":
                messagebox.showinfo("Устройства Windows", ("\n".join(names) or "Список недоступен или пуст.")
                                    + "\n\nЗахват не запускался. Номера OpenCV могут отличаться от порядка списка.")
        if self.stream is not None and not self.paused:
            try:
                if self.pending is None:
                    self.pending = self.stream.get_nowait()
                item = self.pending
                if isinstance(item, Exception):
                    reason = str(item)
                    if not reason or not ("А" <= reason[0].upper() <= "Я"):
                        reason = "Не удалось выполнить анализ. Проверьте видео, CSV, модель и зависимости."
                    self.finish(reason)
                elif item is None:
                    self.finish(None if self.count else "Нет доступных кадров.")
                else:
                    now = time.monotonic()
                    if self.epoch is None:
                        self.epoch = now - item.ms / 1000
                    if self.check or isinstance(self.source, Webcam) or now >= self.epoch + item.ms / 1000:
                        self.pending = None
                        self.show_frame(item)
            except queue.Empty:
                pass
            except sqlite3.Error:
                self.finish("Не удалось сохранить событие. Проверьте доступ к журналу.")
        self.poll_id = self.window.after(8 if self.stream is not None else 60, self.poll)

    def show_frame(self, item):
        key = self.db.record(self.run_id, item)
        if key is not None:
            self._refresh_journal(key if item.event == "alert" else self.selected)
            self.alert = item.event != "recovered"
        self.count += 1
        self.known += item.pose is not None
        self.fps_clock.append(time.monotonic())
        fps = (len(self.fps_clock)-1) / max(1e-6,self.fps_clock[-1]-self.fps_clock[0])
        h, w = item.frame.shape[:2]
        self.clock.configure(text=stamp(item.ms))
        if isinstance(self.source, Webcam):
            self.source_label.configure(text=f"● Камера активна • {self.source.name}", fg="#ffae90")
            self.camera_state.configure(text=f"● Работает  № {self.source.index}", fg="#ffae90")
        rate = f"{fps:.1f}".replace(".", ",") if len(self.fps_clock)>1 else "—"
        self.progress.configure(text=f"{w} × {h}   ·   {rate} кадр/с")
        self.pose_rate.configure(text=f"Доступность позы   {self.known/self.count:.0%}    ·    "
                                     f"Кадры  {self.known}/{self.count}")
        text, fg, bg = status(item, self.alert)
        self.state.configure(text=text, fg=fg, bg=bg)
        self.trends.update(item)
        self.timeline.update(item, key)
        self.last_item = item
        self.render_image()

    def render_image(self):
        if self.last_item is None:
            return
        data = image_for(self.last_item, self.display.get())
        self.frame = Image.fromarray(data[:, :, ::-1].copy()) if data is not None else None
        if self.frame is None:
            self.hint = "Недостаточно данных для отображения"
        self.draw()

    def draw(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 2 or h < 2:
            return
        self.canvas.delete("all")
        if self.frame is not None:
            scale = min(w / self.frame.width, h / self.frame.height)
            size = max(1, round(self.frame.width * scale)), max(1, round(self.frame.height * scale))
            self.photo = ImageTk.PhotoImage(self.frame.resize(size, Image.Resampling.BILINEAR))
            self.canvas.create_image(w//2, h//2, image=self.photo)
        else:
            x, y = w//2, h//2 - 28
            self.canvas.create_oval(x-26, y-26, x+26, y+26, outline="#65d5bf", width=2)
            self.canvas.create_polygon(x-6, y-11, x+11, y, x-6, y+11, fill="#65d5bf")
            self.canvas.create_text(x, y+56, text=self.hint, fill=WHITE, width=w-40,
                                    justify="center", font=font(18, True))

    def finish(self, error=None):
        self.stop.set()
        self.stream = self.pending = None
        self.toggle.configure(state="disabled")
        self.halt.configure(state="disabled")
        self.begin.configure(state="normal")
        if isinstance(self.source, Webcam):
            self.camera_state.configure(text="Недоступна", fg="#ffbb94")
            self.source_label.configure(text="Камера недоступна", fg="#ffbb94")
            error = error or "Получение кадров прервано. Проверьте подключение и повторите запуск."
        self.progress.configure(text=f"Завершено   ·   Кадров {self.count}")
        if error:
            self.exit_code = 1
            self.progress.configure(text="Анализ прерван")
            self.state.configure(text="Нет наблюдения", fg=MUTED, bg=BG)
            self.trends.reset()
            self.pose_rate.configure(text="Нет текущих данных о позе")
            self.frame, self.hint = None, error
            self.last_item = self.photo = None
            self.draw()
        if self.check:
            print(f"Источник: {self.source.name if self.source else SCHEME}. "
                  f"Кадров: {self.count}. Тревог за запуск: "
                  f"{sum(r['run_id'] == self.run_id for r in self.rows.values())}. "
                  f"Итог: {error or 'завершено'}", flush=True)
            self.window.after(100, self.close)

    def close(self):
        self.request += 1
        if self.stop:
            self.stop.set()
        if self.poll_id:
            self.window.after_cancel(self.poll_id)
        self.window.destroy()


class RussianParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Проверьте параметры запуска. Справка доступна по команде start.cmd --help\n")


def main():
    parser = RussianParser(description="Локальный просмотр и журнал тревог", add_help=False,
                           usage=argparse.SUPPRESS)
    parser._positionals.title = "Источник"
    parser._optionals.title = "Параметры"
    parser.add_argument("-h", "--help", action="help", help="показать справку")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("video", type=Path, nargs="?", metavar="ВИДЕО", help="путь к локальной записи")
    group.add_argument("--demo", action="store_true", help="синтетическая схема движения")
    group.add_argument("--urfd", action="store_true", help="локальный пример URFD fall-01")
    group.add_argument("--webcam", action="store_true", help="подготовить режим камеры без захвата")
    group.add_argument("--telegram-setup", action="store_true", help="мастер подключения Telegram")
    parser.add_argument("--camera-index", type=int, default=0, metavar="N",
                        help="индекс веб-камеры OpenCV, по умолчанию 0")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, metavar="ФАЙЛ", help="журнал SQLite")
    parser.add_argument("--check", action="store_true", help="проверить запуск с автоматическим выходом")
    args = parser.parse_args()
    if not 0 <= args.camera_index <= 99 or (args.camera_index and not args.webcam):
        parser.error("Неверный индекс камеры")
    root = tk.Tk()
    try:
        with Journal(args.db, simulation=args.check) as db:
            if args.telegram_setup:
                from telegram_setup import telegram_setup
                root.withdraw()
                wizard = telegram_setup(root, db)
                if args.check:
                    root.after(350, wizard.destroy)
                    print("Открыт мастер Telegram. Связь с внешним API не проверялась.")
                root.wait_window(wizard)
                root.destroy()
                return 0
            app = App(root, db, args.check, args.camera_index)
            if args.webcam:
                app.select_mode("Веб-камера")
                if args.check:
                    from camera import live
                    print(f"Готов режим веб-камеры № {args.camera_index}. Захват не запускался.")
                    root.after(300, app.close)
            elif args.urfd and not (SAMPLE.is_file() and SAMPLE.with_suffix(".csv").is_file()):
                message = "Для примера нужны локальные fall-01.mp4 и fall-01.csv."
                if args.check:
                    print(message)
                    return 1
                messagebox.showerror("Нет локального примера", message)
            elif args.video or args.urfd or args.demo or args.check:
                root.after(100, app.start, SAMPLE if args.urfd else args.video)
            root.mainloop()
            return app.exit_code
    except (sqlite3.Error, OSError, ValueError):
        text = "Не удалось открыть журнал SQLite. Проверьте права на запись."
        print(text)
        if not args.check:
            messagebox.showerror("Ошибка", text)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
