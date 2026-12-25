"""Визуальные компоненты мониторинга и выбор режима изображения."""

from collections import deque
import tkinter as tk
from tkinter import ttk

from journal import EVENTS


INK, MUTED, ACCENT = "#12273c", "#51677a", "#007667"
BG, PALE, DARK, LINE = "#eff3f6", "#d9f6ec", "#0c1a2a", "#dce5eb"
WHITE, RED, PEACH = "#ffffff", "#ad3022", "#ffe4de"
BLUE, ORANGE, YELLOW = "#165ab1", "#a94504", "#886100"
STEEL, NAV, MINT = "#172b43", "#102238", "#68e5c8"
MODES = ("Только скелет", "Видео и скелет", "Исходное видео")
COLORS = {"alert": RED, "inactive": ORANGE, "recovered": BLUE}


def font(size=14, bold=False):
    return ("Segoe UI Semibold" if bold else "Segoe UI", -size)


def label(parent, text="", size=14, fg=INK, bold=False, **kw):
    return tk.Label(parent, text=text, font=font(size, bold), bg=parent["bg"],
                    fg=fg, anchor="w", padx=0, pady=0, **kw)


def button(parent, text, action, bg=BG, fg=INK):
    return tk.Button(parent, text=text, command=action, bg=bg, fg=fg,
                     activebackground="#bee8e0", activeforeground=INK,
                     disabledforeground="#97a6b0", cursor="hand2", relief="flat",
                     overrelief="flat", font=font(14, True), padx=11, pady=5, bd=0)


def stamp(ms):
    minutes, rest = divmod(int(ms), 60000)
    return f"{minutes:02d}:{rest // 1000:02d},{rest % 1000:03d}"


def number(x, suffix=""):
    return "—" if x is None else f"{float(x):.2f}".replace(".", ",") + suffix


def table(parent, columns, rows=4):
    area = tk.Frame(parent, bg=WHITE)
    area.pack(fill="both", expand=True)
    view = ttk.Treeview(area, columns=[c[0] for c in columns],
                        show="headings", selectmode="browse", height=rows)
    for col, title, width in columns:
        view.heading(col, text=title, anchor="w")
        view.column(col, width=width, minwidth=40)
    scroll = ttk.Scrollbar(area, command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    view.pack(fill="both", expand=True)
    return view


def set_style():
    style = ttk.Style()
    style.theme_use("clam")
    style.configure("Treeview", rowheight=32, font=font(13), foreground=INK,
                    background=WHITE, fieldbackground=WHITE, borderwidth=0,
                    bordercolor=WHITE, lightcolor=WHITE, darkcolor=WHITE)
    style.map("Treeview", background=[("selected", PALE)], foreground=[("selected", ACCENT)])
    style.configure("Treeview.Heading", font=font(12, True), borderwidth=0,
                    foreground=MUTED, background=BG, padding=(2, 5))
    style.configure("TCombobox", padding=(6, 6), borderwidth=1,
                    bordercolor=LINE, arrowcolor=ACCENT, arrowsize=13)
    style.map("TCombobox", fieldbackground=[("readonly", WHITE)],
              foreground=[("readonly", INK)], selectbackground=[("readonly", WHITE)],
              selectforeground=[("readonly", INK)])
    style.configure("Vertical.TScrollbar", troughcolor=BG, background=LINE, borderwidth=0,
                    arrowcolor=MUTED, arrowsize=11, lightcolor=LINE, darkcolor=LINE)


def image_for(item, mode):
    """Приватность закрыта по умолчанию. При отсутствии скелета кадр не выводится."""
    if mode == MODES[1]:
        return item.frame
    if mode == MODES[2]:
        return getattr(item, "original", None)
    return getattr(item, "skeleton", None)


def status(item, alert):
    if item.pose is None or item.angle is None:
        return "Поза неизвестна", MUTED, BG
    if item.event == "recovered" or item.state == "Восстановление":
        return item.state, BLUE, "#e1efff"
    if item.event == "inactive" or item.state == EVENTS["inactive"]:
        return item.state, ORANGE, "#ffeadc"
    if item.event == "alert" or alert:
        return item.state, RED, PEACH
    if item.angle >= 35 and (item.drop or 0) >= .2:
        return "Наклон со снижением", YELLOW, "#fff3c9"
    return item.state, ACCENT, PALE


class Trends:
    """Четыре шкалы последних пяти секунд. Пробелы в наблюдениях не соединяются."""

    dimensions = (("Наклон", BLUE, 0, 100), ("Спуск, L", ACCENT, -.4, 1.4),
                  ("Скорость, L/с", "#7751af", -.5, 2.5), ("Качество позы", "#007490", 0, 1))

    def __init__(self, parent):
        self.items = deque(maxlen=600)
        self.charts = []
        area = tk.Frame(parent, bg=WHITE)
        area.pack(fill="x", pady=(8, 0))
        for i, (title, color, *_limits) in enumerate(self.dimensions):
            area.columnconfigure(i % 2, weight=1, uniform="col")
            box = tk.Frame(area, bg=WHITE)
            box.grid(row=i//2, column=i%2, padx=(0, 9) if i%2 == 0 else (9, 0),
                     pady=(0, 7), sticky="ew")
            latest = label(box, "—", 15, color, True)
            latest.configure(anchor="e", width=7)
            latest.pack(side="top", anchor="e")
            label(box, title, 12, MUTED).place(x=0, y=2)
            line = tk.Canvas(box, bg="#f5f8fb", height=24, width=100, highlightthickness=0)
            line.pack(fill="x", pady=(3, 0))
            self.charts.append((line, latest))

    def reset(self):
        self.items.clear()
        for line, latest in self.charts:
            line.delete("all")
            latest.configure(text="—")

    def update(self, item):
        quality = getattr(item, "quality", None)
        values = (item.angle, item.drop, item.speed, quality)
        self.items.append((item.ms, values))
        while self.items and self.items[0][0] < item.ms-5000:
            self.items.popleft()
        for i, ((line, latest), (_, color, low, high)) in enumerate(zip(self.charts, self.dimensions)):
            v = values[i]
            text = number(v)
            if i == 0 and v is not None:
                text = f"{v:.0f}°"
            latest.configure(text=text)
            w, h = line.winfo_width(), line.winfo_height()
            line.delete("all")
            if low < 0:
                base = 2 + high/(high-low)*(h-4)
                line.create_line(0, base, w, base, fill=LINE)
            pts = []
            prev = 0
            for t, row in self.items:
                if row[i] is None or t-prev > 250:
                    if len(pts) >= 4:
                        line.create_line(*pts, fill=color, width=2)
                    pts = []
                if row[i] is not None:
                    y = max(0, min(1, (high-row[i])/(high-low)))
                    x = (1-(item.ms-t)/5000)*(w-3)
                    pts.extend((x, 2+y*(h-4)))
                prev = t
            if len(pts) >= 4:
                line.create_line(*pts, fill=color, width=2)


class Timeline:
    def __init__(self, parent):
        self.bar = tk.Canvas(parent, height=48, width=80, bg=WHITE, highlightthickness=0)
        self.bar.pack(side="bottom", fill="x")
        self.bar.bind("<Configure>", lambda _: self.draw())
        self.reset()

    def reset(self):
        self.events = deque(maxlen=3)
        self.time = 0
        self.draw()

    def update(self, item, key):
        self.time = item.ms
        if key:
            self.events.append((item.ms, item.event, key))
        self.draw()

    def draw(self):
        bar = self.bar
        bar.delete("all")
        width = bar.winfo_width()
        bar.create_line(16, 11, width-16, 11, fill=LINE, width=3)
        if not self.events:
            bar.create_text(15, 29, text="Метки текущего сеанса появятся здесь", font=font(13),
                            fill=MUTED, anchor="w")
            return
        names = {"alert": "Сигнал", "inactive": "Покой", "recovered": "Подъём"}
        for n, (ms, event, key) in enumerate(self.events):
            x = 16 + ms / max(1, self.time) * (width-32)
            color = COLORS[event]
            bar.create_oval(x-5, 6, x+5, 16, fill=color, outline=WHITE)
            text = f"№{key}  {stamp(ms)}  {names[event]}"
            bar.create_text(15 + n*(width-22)/3, 30, text=text, font=font(12, True),
                            fill=color, anchor="w")
