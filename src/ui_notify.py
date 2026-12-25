"""Мастер Telegram для Qt. Хранилище, проверка привязки и очередь общие для приложения."""

import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QMessageBox, QWidget

from design import Button, DEEP, DIM, INK, TEXT, Page, label, layout, rule
from ui_history import scroll
from journal import setting
from notify import bind, disconnect, permissions,recipient
from ui_policy import RemoteControls
from telegram_api import BotError, Pairing, TelegramAPI, environment, masked


class CommandField(QLineEdit):
    """Копирование доступно только до окончания действия запроса."""
    def __init__(self,parent):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setDragEnabled(False)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.setAccessibleName("Текущая команда привязки")
        self.setMinimumWidth(140)
        self.setFixedHeight(38)

    def keyPressEvent(self,event):
        if event.matches(QKeySequence.Copy):
            self.parent().copy_all()
            return
        super().keyPressEvent(event)


class PairCommand(QWidget):
    """Команда существует только в оперативной памяти. Буфер читается лишь после явного копирования."""
    def __init__(self,clipboard=None,clock=time.monotonic):
        super().__init__()
        self.clipboard=clipboard
        self.clock=clock
        self.expires=0
        self.issued=None
        self.field=CommandField(self)
        self.button=Button("Скопировать команду",self.copy_all,kind="primary")
        self.button.setFixedWidth(178)
        self.box=layout(self,gap=5)
        self.box.addWidget(self.field,1)
        self.box.addWidget(self.button)
        self.revoke()

    def expose(self,command,expiry):
        self.expires=expiry
        self.field.setText(command)
        self.field.setCursorPosition(0)
        self.field.setEnabled(True)
        self.button.setEnabled(True)
        self.button.setText("Скопировать команду")
        self.show()
        self.tick()

    def revoke(self):
        self.expires=0
        self.field.clear()
        self.field.setEnabled(False)
        self.button.setEnabled(False)
        self.hide()

    def copy_all(self):
        self.tick()
        if self.expires and self.button.isEnabled() and self.field.text():
            command=self.field.text()
            try:
                target=self.clipboard if self.clipboard is not None else QApplication.clipboard()
                target.setText(command)
                self.issued=(command,self.expires)
                self.button.setText("Скопировано")
            except RuntimeError:
                self.button.setText("Повторить")

    def tick(self):
        now=self.clock()
        if self.expires and now>=self.expires:
            self.revoke()
        if self.issued is not None and now>=self.issued[1]:
            expected,self.issued=self.issued[0],None
            try:
                target=self.clipboard if self.clipboard is not None else QApplication.clipboard()
                if target.text()==expected:
                    target.clear()
            except RuntimeError:
                pass


def service(db):
    linked = not db.simulation and bool(setting(db.db, "generation"))
    return dict(name=db.service_status(), connected=linked,low=db.low_options(),
                recipient=recipient(db),
                enabled=linked and setting(db.db,"live")=="1",
                ready=bool(linked and db.service and db.service.ready), demo=db.demo_armed)


class Notifications(Page):
    def __init__(self,app):
        super().__init__(6,"Уведомления","Локальный журнал работает и без сети. Канал Telegram подключается отдельно.")
        self.app=app
        self.stop=None
        self.pending=None
        self.pending_secret=None
        self.key=None
        self.token_from_env=False
        self.generation=0
        self.sending=False
        row=layout(gap=16)
        self.col.addLayout(row,1)
        left=scroll(row)
        left.addWidget(label("Telegram",21,INK,"medium"))
        self.mode=label("Загрузка настроек…",17,DEEP,"medium",wrap=True)
        left.addWidget(self.mode)
        left.addWidget(rule())
        self.instruction=label("",14,TEXT,wrap=True)
        left.addWidget(self.instruction)
        self.field=QLineEdit()
        self.field.setPlaceholderText("Токен выделенного бота")
        self.field.setEchoMode(QLineEdit.Password)
        self.field.setFixedHeight(39)
        self.field.setMaxLength(150)
        left.addWidget(self.field)
        self.token=Button("Проверить и получить код",lambda:self.begin(False),"link","primary")
        self.env=Button("Взять из переменных среды",lambda:self.begin(True))
        self.prompt=PairCommand()
        self.time=label("",14,TEXT)
        self.approve=Button("Подтвердить получателя",self.confirm,"check","primary")
        self.cancel=Button("Отменить привязку",self.abort,"close")
        self.live=QCheckBox("Отправлять тревоги в Telegram")
        self.live.setToolTip("Только для явно запущенной веб-камеры")
        self.demo=QCheckBox("Разрешить один тестовый инцидент")
        self.demo.setToolTip("Разрешение только на следующее новое событие при просмотре файла с уточнениями")
        self.live.clicked.connect(self.switch)
        self.demo.clicked.connect(self.switch)
        self.low=QCheckBox("Отправлять предупреждение о низкой позе")
        self.low.setToolTip("Камера требует разрешения тревог, файл — отдельного разового теста. "
                            "При демонстрационном пороге 5 с отправка предупреждения отключена.")
        self.low.clicked.connect(self.switch_low)
        self.low_busy=False
        self.low_hint=label("",13,TEXT,wrap=True)
        self.low_hint.setMinimumHeight(36)
        self.send=Button("Отправить тестовое уведомление",lambda:self.test(False),"send","primary")
        self.retry=Button("Переподключиться",self.reconnect,"refresh")
        self.forget=Button("Отключить и забыть чат",self.unlink,"close")
        self.unlinked=[self.field,self.token,self.env]
        self.linked=[self.send,self.live,self.demo,self.retry,self.forget]
        self.pair=[self.prompt,self.time,self.approve,self.cancel]
        for w in [self.token,self.env,*self.pair,*self.linked]:
            left.addWidget(w)
        left.addWidget(rule())
        left.addWidget(self.low)
        left.addWidget(self.low_hint)
        self.feedback=label("",14,DEEP,wrap=True)
        left.addWidget(self.feedback)
        left.addStretch()
        right=scroll(row)
        right.addWidget(label("Снимок и видео",20,INK,"medium"))
        self.media=RemoteControls(app)
        right.addWidget(self.media)
        right.addWidget(Button("К настройкам сохранения",lambda:app.go(6),"settings"))
        right.addStretch()
        actions=layout(gap=8)
        self.col.addLayout(actions)
        self.local=Button("Проверить локально без отправки",lambda:self.test(True),"diag")
        actions.addWidget(self.local)
        self.receipt=label("",15,DEEP,"medium",wrap=True)
        actions.addWidget(self.receipt,1)
        self.inspect=Button("Открыть запись",lambda:app.history(self.key),"right","primary")
        self.inspect.hide()
        actions.addWidget(self.inspect)
        self.col.addWidget(label("«Принято API» — ответ сервера. Команды доступны в привязанном чате при запущенном приложении и доступе к сети.",
                                 13,TEXT,wrap=True))
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(250)
        self.set_context(dict(name="Имитация",connected=False,ready=False,demo=False,enabled=False))

    def set_context(self,data):
        self.mode.setText(data["name"])
        self.media.recipient(data)
        if self.stop is not None:
            return
        linked=data["connected"]
        simulation=self.app.jobs.simulation
        for w in self.pair:
            w.hide()
        for w in self.unlinked:
            w.setVisible(not linked)
            w.setEnabled(not simulation)
        for w in self.linked:
            w.setVisible(linked)
        self.send.setEnabled(data["ready"] and not self.sending)
        self.live.setChecked(data["enabled"])
        self.demo.setChecked(data["demo"])
        if not self.low_busy:
            low=data.get("low",{})
            self.low.setChecked(bool(low.get("outbound")) and not low.get("demo"))
            self.low.setEnabled(linked and not simulation and not low.get("demo"))
            self.low_hint.setText("Для демонстрации на 5 с внешняя отправка предупреждения отключена."
                                  if low.get("demo") else "Срабатывает отдельно от падения. "
                                  "Нужны привязка и разрешение для соответствующего источника.")
        if linked:
            text="Постоянное разрешение относится к веб-камере. Для файла разрешается только один " \
                 "новый тестовый инцидент с обновлениями."
        elif simulation:
            text="Изолированный сеанс. Внешняя отправка и доступ к учётным данным отключены. " \
                 "Для привязки запустите программу с постоянным журналом."
        else:
            text="Создайте отдельного бота у @BotFather командой /newbot. Введите токен здесь. " \
                 "После вашего подтверждения он сохранится в диспетчере учётных данных Windows."
        self.instruction.setText(text)

    def test(self,local):
        if not local and (self.sending or self.app.jobs.simulation):
            return
        if not local:
            self.sending=True
            self.send.setEnabled(False)
        def done(key):
            self.key=key
            self.inspect.show()
            self.receipt.setText(f"Тест № {key}  /  "+("Имитация" if local else "В очереди"))
            self.app.refresh()
        def failed(message):
            self.sending=False
            self.feedback.setText(message)
        self.app.jobs.sql(lambda db:db.test_alert(local=local),done,failed)

    def refresh(self):
        key=self.key
        def read(db):
            return service(db),[dict(r) for r in db.notifications(key)] if key else []
        def show(result):
            data,rows=result
            if key and self.key==key and rows:
                state=rows[-1]["status"]
                self.sending=state in ("В очереди","Отправка")
                self.receipt.setText(f"Тест № {key}  /  {state}\n{rows[-1]['error']}".strip())
            self.set_context(data)
        self.app.jobs.sql(read,show)

    def abort(self,text="Привязка отменена."):
        self.generation+=1
        if self.stop:
            self.stop.set()
            self.stop=None
        if self.pending:
            self.pending.close()
        self.pending=self.pending_secret=None
        self.field.clear()
        self.prompt.revoke()
        self.time.clear()
        self.feedback.setText(text)
        self.refresh()

    def begin(self,from_env):
        if self.app.jobs.simulation or self.stop:
            return
        typed=self.field.text().strip() if not from_env else ""
        self.field.clear()
        self.token_from_env=from_env
        self.stop=stop=threading.Event()
        current=self.generation
        for w in self.unlinked:
            w.hide()
        self.cancel.show()
        self.feedback.setText("Проверка подключения…")

        def progress(pair):
            if current!=self.generation:
                return
            self.pending=pair
            self.instruction.setText(f"Откройте @{pair.me['username']} и нажмите «Запустить». "
                                     "Отправьте команду в личном чате бота. Не сообщайте этот код другим людям.")
            if pair.code and not pair.candidate:
                self.prompt.expose("/link "+pair.code,pair.until)
            self.time.show()
            self.feedback.clear()

        def run():
            pair=None
            try:
                token,chat=environment() if from_env else (typed,None)
                pair=Pairing(TelegramAPI(token),chat)
                if not stop.is_set():
                    self.app.jobs.done.emit(progress,pair)
                while not stop.is_set():
                    if pair.poll():
                        return pair,token
            except Exception:
                if pair:
                    pair.close()
                raise
            finally:
                if stop.is_set() and pair:
                    pair.close()

        def found(result):
            if current!=self.generation or not result:
                if result:
                    result[0].close()
                return
            pair,secret=result
            self.pending=pair
            self.pending_secret=secret
            self.prompt.revoke()
            self.instruction.setText(f"Запрос получен из личного чата {masked(pair.candidate[0])}. "
                                     "Подтвердите получателя только при совпадении с вашим действием.")
            self.approve.setEnabled(True)
            self.approve.show()

        self.app.jobs.work(run,found,lambda msg:self.abort(msg) if current==self.generation else None)

    def tick(self):
        self.prompt.tick()
        if self.stop and self.pending:
            left=self.pending.until-time.monotonic()
            if left<=0:
                self.abort("Код истёк. Запросите новый код.")
            else:
                self.time.setText(f"Код действителен ещё {int(left)} с")

    def confirm(self):
        pair=self.pending
        if not pair or not pair.candidate or self.app.jobs.simulation or not self.pending_secret:
            return
        secret=self.pending_secret
        self.pending_secret=None
        self.approve.setEnabled(False)
        env=self.token_from_env
        self.app.jobs.sql(lambda db:bind(db,pair,secret,approved=True,use_env=env),
                          lambda _:self.abort("Чат подтверждён. Автоматические тревоги выключены."),self.abort)

    def switch(self):
        live,demo=self.live.isChecked(),self.demo.isChecked()
        self.app.jobs.sql(lambda db:permissions(db,live,demo),
                          lambda _:self.feedback.setText("Параметры обновлены."))

    def switch_low(self,enabled):
        if self.app.jobs.simulation or self.low_busy:
            return
        self.low_busy=True
        self.low.setEnabled(False)
        def update(db):
            options=db.low_options()
            if enabled and options["demo"]:
                raise ValueError("Для демонстрации на 5 с отправка предупреждения отключена.")
            return db.configure_low(**(options|{"outbound":bool(enabled)}))
        def finish(text):
            self.low_busy=False
            self.feedback.setText(text)
            self.refresh()
        self.app.jobs.sql(update,lambda _:finish("Разрешение обновлено."),finish)

    def reconnect(self):
        def do(db):
            if db.service and db.service.worker.is_alive():
                return "Служба работает. При сетевой ошибке она повторит подключение."
            db.stop_service()
            db.resume()
            return "Повторное подключение запрошено."
        self.app.jobs.sql(do,self.feedback.setText)

    def unlink(self):
        box=QMessageBox(QMessageBox.Warning,"Отключение","Забыть привязанный чат и остановить отправку?",parent=self)
        confirm=box.addButton("Отключить",QMessageBox.AcceptRole)
        box.addButton("Отмена",QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is confirm:
            def done(_):
                self.abort("Привязка удалена.")
                self.app.media.request()
            self.app.jobs.sql(disconnect,done)
