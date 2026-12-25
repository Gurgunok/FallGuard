"""Локальный мастер. При открытии нет запроса токена из Windows или среды."""
import queue
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import messagebox

from journal import setting
from notify import bind, disconnect, permissions
from telegram_api import BotError, Pairing, TelegramAPI, environment, masked


def telegram_setup(parent, db):
    return Wizard(parent, db).window


class Wizard:
    def __init__(self, parent, db):
        self.journal = db
        self.window = tk.Toplevel(parent)
        w = self.window
        w.title("FallGuard  ·  Telegram")
        w.configure(bg="#f2f6f8")
        w.geometry("730x586")
        w.minsize(700, 565)
        self.body = tk.Frame(w, bg="white", padx=23, pady=14)
        self.body.pack(fill="both", expand=True, padx=14, pady=12)
        self.info = tk.StringVar(w, "")
        self.top = tk.StringVar(w, "")
        self.token, self.use_env = "", False
        self.inbox = queue.Queue()
        self.req, self.test_key, self.sim_key = None, None, None
        self.timer_id = None
        self.stop = threading.Event()
        self.window.bind("<Destroy>", self.closed, add="+")
        self.show()
        self.tick()

    def closed(self, event):
        if event.widget is self.window:
            if self.timer_id is not None:
                self.window.after_cancel(self.timer_id)
                self.timer_id = None
            self.stop.set()
            self.token = ""
            if self.req:
                self.req.close()

    def label(self, msg=None, size=15, color="#193549", bold=False, var=None, gap=4):
        lab = tk.Label(self.body, text=msg or "", textvariable=var, fg=color, bg="white",
                       justify="left", anchor="w", wraplength=626,
                       font=("Segoe UI", -size, "bold" if bold else "normal"))
        lab.pack(fill="x", pady=gap)
        return lab

    def bar(self):
        bar = tk.Frame(self.body, bg="white")
        bar.pack(fill="x", pady=5)
        return bar

    def button(self, bar, title, action, primary=False, disabled=False):
        btn = tk.Button(bar, text=title, command=action, bg="#00695e" if primary else "#e4edf1",
                        fg="white" if primary else "#173348", relief="flat", border=0,
                        font=("Segoe UI", -14, "bold"), padx=12, pady=7, cursor="hand2",
                        state="disabled" if disabled else "normal")
        btn.pack(side="left", padx=(0, 7))
        return btn

    def show(self):
        for widget in self.body.winfo_children():
            widget.destroy()
        j = self.journal
        self.label("Уведомления в Telegram", 23, bold=True)
        self.label(var=self.top, size=15, color="#00695e", bold=True)
        self.test_button = None
        if not j.simulation and setting(j.db, "generation"):
            self.connected()
        elif self.req and self.req.candidate:
            self.confirmation()
        elif self.req:
            self.label("Откройте @" + self.req.me["username"] + " и нажмите «Запустить».", 17)
            self.label("Отправьте в личный чат бота команду целиком. Код действует пять минут. "
                       "Не показывайте его другим людям.")
            self.label("/link " + self.req.code, 24, "#00695e", True)
            self.timer = self.label("Ожидание команды")
            self.button(self.bar(), "Отменить привязку", self.cancel)
        else:
            self.label("Создайте отдельного бота командой /newbot у @BotFather. "
                       "Введите токен только в это поле. Значение сохранится в диспетчере "
                       "учётных данных Windows после подтверждения.", gap=6)
            self.label("Токен бота", bold=True)
            self.entry = tk.Entry(self.body, show="●", font=("Segoe UI", -16), relief="solid",
                                  borderwidth=1, exportselection=False)
            self.entry.pack(fill="x", ipady=5, pady=(0, 5))
            b = self.bar()
            self.verify = self.button(b, "Проверить и получить код", lambda: self.begin(False),
                                      True, j.simulation)
            self.env = self.button(b, "Взять из переменных среды", lambda: self.begin(True),
                                   disabled=j.simulation)
            self.label("При выборе второго способа нужны TELEGRAM_BOT_TOKEN и, по желанию, "
                       "TELEGRAM_CHAT_ID. Заданный номер ограничивает выбор чата. "
                       "Для обеих схем требуется подтверждение владельца.", 14, "#456173")
            if j.simulation:
                self.entry.configure(state="disabled")
                self.label("Проверочный режим. Внешние вызовы отключены.", 14, "#a74426")
        self.label(var=self.info, size=14, color="#964020", gap=7)
        if not self.req:
            self.button(self.bar(), "Проверить локально без отправки", self.local_test)
        self.button(self.bar(), "Закрыть", self.window.destroy)

    def connected(self):
        j = self.journal
        self.label("Личный чат " + masked(setting(j.db, "chat")) +
                   ". Снимки, имена и видео не передаются. Серверный ответ и действия человека "
                   "фиксируются отдельно.", 15)
        self.test_button = self.button(self.bar(), "Отправить тестовое уведомление",
                                       self.send_test, True, True)
        self.live = tk.BooleanVar(self.window, setting(j.db, "live") == "1")
        self.demo = tk.BooleanVar(self.window, j.demo_armed)
        for label, var in (("Отправлять тревоги в Telegram", self.live),
                           ("Разрешить один тестовый инцидент при показе видео", self.demo)):
            tk.Checkbutton(self.body, text=label, variable=var, bg="white",
                           activebackground="white", font=("Segoe UI", -15),
                           fg="#18344a", anchor="w", command=self.switch).pack(fill="x", pady=3)
        self.label("Первый переключатель относится только к веб-камере. Второй разрешает "
                   "следующую тревогу файла или схемы с её уточнениями. При закрытии приложения "
                   "это разрешение сбрасывается.", 14, "#456173")
        b = self.bar()
        self.button(b, "Переподключиться", self.reconnect)
        self.button(b, "Отключить и забыть чат", self.unpair)

    def begin(self, use_env):
        if self.journal.simulation:
            return
        self.use_env = use_env
        try:
            self.token, chat = environment() if use_env else (self.entry.get().strip(), None)
            self.entry.delete(0, "end")
            api = TelegramAPI(self.token)
        except BotError as ex:
            self.token = ""
            self.info.set(str(ex))
            return
        self.verify.configure(state="disabled")
        self.env.configure(state="disabled")
        self.info.set("Проверяем бота и отсутствие webhook…")
        self.stop = threading.Event()
        inbox = self.inbox = queue.Queue()

        def run(stop):
            req = None
            try:
                req = Pairing(api, chat)
                if not stop.is_set():
                    inbox.put(("code", req))
                while not stop.is_set():
                    if req.poll():
                        if not stop.is_set():
                            inbox.put(("match", req))
                        return
            except Exception as ex:
                if req:
                    req.close()
                if not stop.is_set():
                    inbox.put(("error", str(ex) if isinstance(ex, BotError) else "Ошибка подключения"))
            finally:
                if stop.is_set() and req:
                    req.close()

        threading.Thread(target=run, args=(self.stop,), daemon=True, name="FallGuard-pair").start()

    def cancel(self, reason="Привязка отменена."):
        self.stop.set()
        if self.req:
            self.req.close()
        self.req = None
        self.token = ""
        self.inbox = queue.Queue()
        self.info.set(reason)
        self.show()

    def confirmation(self):
        self.label("Получатель найден", 18, bold=True)
        self.label("В боте @" + self.req.me["username"] + " команду с правильным кодом отправил "
                   "владелец личного чата " + masked(self.req.candidate[0]) + ". "
                   "Подтвердите, только если это были вы. При сомнениях отмените привязку.", 16)
        self.timer = self.label("")
        b = self.bar()
        self.button(b, "Подтвердить получателя", self.accept, True)
        self.button(b, "Отмена", self.cancel)

    def accept(self):
        try:
            bind(self.journal, self.req, self.token, approved=True, use_env=self.use_env)
        except BotError as ex:
            return self.cancel(str(ex))
        except Exception:
            return self.cancel("Не удалось сохранить привязку. Проверьте права на запись.")
        self.req = None
        self.token = ""
        self.info.set("Привязка сохранена. Автоматические отправки выключены.")
        self.show()

    def switch(self):
        try:
            permissions(self.journal, self.live.get(), self.demo.get())
            self.info.set("Настройки сохранены.")
        except (BotError, sqlite3.Error):
            self.info.set("Проверьте привязку и права записи журнала.")
            self.show()

    def send_test(self):
        try:
            self.test_key = self.journal.test_alert()
            self.test_button.configure(state="disabled")
        except (sqlite3.Error, ValueError):
            self.info.set("Бот пока недоступен. Проверьте привязку и подключение.")

    def reconnect(self):
        service = self.journal.service
        if service and service.worker.is_alive():
            self.info.set("Служба уже запущена. При сетевом сбое повтор выполняется автоматически.")
            return
        self.journal.stop_service()
        self.info.set("Подключаемся повторно…")
        self.journal.resume()

    def unpair(self):
        if not messagebox.askyesno("Отключение", "Остановить отправку и удалить локальную привязку?",
                                   parent=self.window):
            return
        self.test_key = None
        try:
            disconnect(self.journal)
            self.info.set("Привязка удалена. Токен в переменных среды при необходимости удалите вручную.")
        except BotError:
            self.info.set("Проверьте удаление записи FallGuard в диспетчере учётных данных Windows.")
        except sqlite3.Error:
            self.info.set("Проверьте доступ к журналу перед отключением.")
        self.show()

    def local_test(self):
        try:
            self.test_key = None
            self.sim_key = self.journal.test_alert(local=True)
            self.info.set(f"ТЕСТ № {self.sim_key}. Имитация записана в журнал. "
                          "Отметьте результат в истории происшествий. Внешних вызовов нет.")
        except sqlite3.Error:
            self.info.set("Не удалось записать тестовый инцидент.")

    def tick(self):
        try:
            self.top.set(self.journal.service_status())
            try:
                kind, value = self.inbox.get_nowait()
                if kind == "error":
                    self.cancel(value)
                else:
                    self.req = value
                    self.info.set("")
                    self.show()
            except queue.Empty:
                pass
            if self.req:
                left = self.req.until - time.monotonic()
                if left <= 0:
                    self.cancel("Код истёк. Запросите новый код.")
                else:
                    self.timer.configure(text=f"До истечения кода осталось {int(left)} с")
            if self.test_button:
                pending = False
                if self.test_key:
                    row = self.journal.notifications(self.test_key)[-1]
                    pending = row["status"] in ("В очереди", "Отправка")
                    self.info.set(f"ТЕСТ № {self.test_key}   {row['status']}   {row['error']}")
                ready = self.journal.service and self.journal.service.ready
                self.test_button.configure(state="normal" if ready and not pending else "disabled")
                if not self.journal.demo_armed:
                    self.demo.set(False)
        except sqlite3.Error:
            self.info.set("Нет доступа к локальному журналу.")
        self.timer_id = self.window.after(250, self.tick)
