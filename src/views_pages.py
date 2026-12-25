"""Вкладки локального журнала. Опрос SQLite не обращается к внешним службам."""

import sqlite3
import sys
import tkinter as tk
from datetime import date
from tkinter import ttk, filedialog, messagebox

from journal import MARKS, EVENTS, DIRECTORIES
from views import (ACCENT, BG, BLUE, INK, LINE, MUTED, NAV, PALE, RED, WHITE,
                   MODES, button, font, label, stamp, table)


NAVIGATION = ("Мониторинг", "Происшествия", "Статистика", "Наблюдаемые лица",
              "Ответственные лица", "Камеры", "Настройки", "Диагностика")
FILTERS = {"Все статусы": "", "Без решения": "open", **{v: k for k, v in {**MARKS, **EVENTS}.items()}}


def title(parent, text, note):
    label(parent, text, 25, INK, True).pack(fill="x")
    label(parent, note, 14, MUTED).pack(fill="x", pady=(5, 18))


def card(parent, **kw):
    box = tk.Frame(parent, bg=WHITE, padx=17, pady=14)
    box.pack(fill="both", expand=True, **kw)
    return box


def rows_for(rows):
    return [(str(row["id"]), row["created"][:19].replace("T", " "), row["source"],
             stamp(row["first_ms"]), EVENTS[row["state"]],
             MARKS.get(row["mark"], "Ожидается"), row["delivery"]) for row in rows]


class Incidents:
    def __init__(self, app, page):
        self.app, self.db = app, app.db
        title(page, NAVIGATION[1], "Показаны все источники. Время регистрации местное, момент тревоги отсчитывается по источнику.")
        box = card(page)
        filters = tk.Frame(box, bg=WHITE)
        filters.pack(fill="x", pady=(0, 15))
        label(filters, "Дата  ГГГГ-ММ-ДД", 13, MUTED).pack(side="left")
        self.date = tk.StringVar(page)
        self.status = tk.StringVar(page, "Все статусы")
        entry = ttk.Entry(filters, textvariable=self.date, width=12, font=font(15))
        entry.pack(side="left", padx=8, ipady=4)
        entry.bind("<Return>", lambda _: self.filter())
        pick = ttk.Combobox(filters, textvariable=self.status, values=list(FILTERS),
                            state="readonly", width=19, font=font(14))
        pick.pack(side="left", padx=6)
        pick.bind("<<ComboboxSelected>>", lambda _: self.filter())
        button(filters, "Применить", self.filter, ACCENT, WHITE).pack(side="left", padx=6)
        button(filters, "Сбросить", self.reset).pack(side="left")
        button(filters, "Экспорт CSV", self.export).pack(side="right")
        actions = tk.Frame(box, bg=WHITE)
        actions.pack(side="bottom", fill="x", pady=(14, 0))
        self.buttons = []
        for code, text in [("ack", "Принять"), ("false", "Ложная тревога"),
                           ("resolved", "Помощь оказана"), (None, "История")]:
            b = button(actions, text, lambda c=code: self.decide(c),
                       ACCENT if code == "ack" else BG, WHITE if code == "ack" else INK)
            b.pack(side="left", padx=(0, 7))
            self.buttons.append((b, code))
        self.counter = label(actions, "", 13, MUTED)
        self.counter.pack(side="right")
        self.table = table(box, [("id", "№", 42), ("date", "Регистрация", 147),
                                  ("source", "Источник", 136), ("at", "Момент", 80),
                                  ("state", "Состояние", 150), ("mark", "Решение", 119),
                                  ("delivery", "Уведомление", 117)])
        self.table.bind("<<TreeviewSelect>>", lambda _: self.selection())
        self.table.bind("<Double-1>", lambda _: self.decide(None))
        self.applied, self.last = ("", ""), None
        self.refresh()

    def selection(self):
        chosen = self.table.selection()
        self.key = int(chosen[0]) if chosen else None
        row = self.rows.get(self.key)
        for b, code in self.buttons:
            disabled = not row or (code and row["mark"] == code)
            b.configure(state="disabled" if disabled else "normal")

    def decide(self, code):
        if self.key is not None:
            if code:
                self.app.mark(code, self.key)
                self.refresh()
            else:
                self.app.details(self.key)

    def filter(self):
        value = self.date.get().strip()
        if value:
            try:
                value = date.fromisoformat(value).isoformat()
            except ValueError:
                messagebox.showwarning("Проверьте дату", "Укажите календарную дату в формате ГГГГ-ММ-ДД.")
                return
        self.applied = (value, FILTERS[self.status.get()])
        self.refresh()

    def reset(self):
        self.date.set("")
        self.status.set("Все статусы")
        self.filter()

    def refresh(self):
        rows = self.db.entries(*self.applied)
        values = rows_for(rows)
        if values == self.last:
            return
        self.rows = {r["id"]: r for r in rows}
        self.last = values
        chosen = self.table.selection()
        self.table.delete(*self.table.get_children())
        for row in values:
            self.table.insert("", "end", iid=row[0], values=row)
        if values:
            key = chosen[0] if chosen and int(chosen[0]) in self.rows else values[0][0]
            self.table.selection_set(key)
            self.table.see(key)
        self.selection()
        self.counter.configure(text=f"Записей   {len(values)}")

    def export(self):
        path = filedialog.asksaveasfilename(title="Сохранить текущую выборку", initialfile="Происшествия.csv",
                                            defaultextension=".csv", filetypes=[("Таблица CSV", "*.csv")])
        if path:
            try:
                count = self.db.export_csv(path, *self.applied)
                messagebox.showinfo("Экспорт", f"Сохранено записей — {count}.")
            except (ValueError, sqlite3.Error, OSError):
                messagebox.showerror("Экспорт", "Проверьте доступ к файлу CSV.")


class Statistics:
    def __init__(self, app, page):
        self.app = app
        title(page, NAVIGATION[2], "Весь локальный журнал, включая повторные показы, учебные события и тестовые уведомления.")
        self.box = card(page)
        self.last = None
        self.refresh()

    def refresh(self):
        data = self.app.db.stats()
        if data == self.last:
            return
        self.last = data
        for widget in self.box.winfo_children():
            widget.destroy()
        label(self.box, f"Всего инцидентов   {data['total']}", 22, bold=True).pack(fill="x")
        label(self.box, "Текущие решения оператора", 16, MUTED).pack(fill="x", pady=(20, 12))
        for name, key, color in [("Без решения", "open", RED), ("Принято", "ack", BLUE),
                                  ("Ложная тревога", "false", MUTED), ("Помощь оказана", "resolved", ACCENT)]:
            row = tk.Frame(self.box, bg=WHITE)
            row.pack(fill="x", pady=9)
            value = data[key]
            label(row, name, 15, width=18).pack(side="left")
            label(row, str(value), 18, color, True, width=5).pack(side="right", padx=(18, 0))
            track = tk.Frame(row, bg=BG, height=13)
            track.pack(side="left", fill="x", expand=True)
            tk.Frame(track, bg=color).place(x=0, y=0, relheight=1, relwidth=value/max(data["total"], 1))
        label(self.box, f"Автоматически отмечено восстановлений   {data['recovered']}", 16,
              BLUE, True).pack(fill="x", pady=(25, 4))
        label(self.box, "Восстановление можно зафиксировать при любом решении оператора. "
              "Качество детектора оценивается отдельно.", 14, MUTED).pack(fill="x")


def show_page(app, page, index):
    if index == 1:
        return Incidents(app, page)
    if index == 2:
        return Statistics(app, page)
    if index in (3, 4, 5):
        title(page, NAVIGATION[index], "Локальный справочник. Участники и ответственные в примере вымышлены.")
        box = card(page)
        if index == 5:
            button(box, "Перейти к выбору камеры", app.prepare_camera, ACCENT, WHITE).pack(
                side="bottom", anchor="e", pady=(12, 0))
        data = app.db.directory(DIRECTORIES[index-3])
        columns = [("id", "№", 50), ("name", "Запись", 240)]
        if index == 5:
            columns.append(("device_index", "Индекс OpenCV", 145))
        columns.append(("note", "Описание", 395))
        grid = table(box, columns)
        for row in data:
            grid.insert("", "end", values=[row[k] for k, *_ in columns])
    elif index == 6:
        title(page, NAVIGATION[index], "При запуске программы камера выключена. Системные параметры доступа меняются в Windows.")
        box = card(page)
        label(box, "Telegram", 20, bold=True).pack(fill="x")
        label(box, "По умолчанию действует локальная имитация. Отправка текста требует отдельного подключения и разрешения.",
              14, MUTED, wraplength=800, justify="left").pack(fill="x", pady=(4, 15))
        button(box, "Настроить Telegram", app.telegram, ACCENT, WHITE).pack(anchor="w")
        tk.Frame(box, bg=LINE, height=1).pack(fill="x", pady=22)
        label(box, "Режим изображения", 19, bold=True).pack(fill="x")
        label(box, "Меняется только локальный экран. В режиме «Только скелет» фон заменяется однотонным.",
              14, MUTED).pack(fill="x", pady=(4, 12))
        for name in MODES:
            tk.Radiobutton(box, text=name, variable=app.display, value=name, command=app.render_image,
                           bg=WHITE, activebackground=PALE, fg=INK, font=font(15)).pack(anchor="w")
    elif index == 7:
        import cv2
        from pipeline import MODEL
        title(page, NAVIGATION[index], "Проверка локальных компонентов. Оборудование не открывается.")
        box = card(page)
        entries = [("Python", sys.version.split()[0]), ("OpenCV", cv2.__version__),
                   ("Tk", str(tk.TkVersion)),
                   ("Модель позы", MODEL.name if MODEL.is_file() else "Файл отсутствует"),
                   ("Проверка SQLite", "Исправна" if app.db.db.execute("PRAGMA quick_check").fetchone()[0] == "ok" else "Ошибка базы"),
                   ("Обработано кадров", str(app.count)),
                   ("Последний источник", app.source_label["text"]),
                   ("Telegram", app.db.service_status())]
        for key, value in entries:
            line = tk.Frame(box, bg=WHITE)
            line.pack(fill="x", pady=8)
            label(line, key, 15, MUTED, width=24).pack(side="left")
            label(line, value, 15, INK, True).pack(side="left")
        button(box, "Проверить ещё раз", lambda: app.navigate(7), ACCENT, WHITE).pack(
            anchor="w", pady=15)
    return None
