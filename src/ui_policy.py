"""Раздельные решения по экрану, хранению и отправке. Все операции журнала — в потоке БД."""

from PySide6.QtCore import QObject, Signal, Qt
from PySide6.QtWidgets import QCheckBox, QMessageBox, QWidget

from design import Button,Combo,DEEP,DIM,INK,TEXT,label,layout,rule

LOCAL={"off":"Выкл.","skeleton":"Только скелет","original":"Исходное видео"}
KEEP={1:"1 день",7:"7 дней",30:"30 дней",90:"90 дней",0:"До ручного удаления"}
REMOTE={"skeleton":"Только скелет","original":"Исходное изображение"}
SEND={"off":"Выкл.","request":"По запросу","auto":"Автоматически после обработки"}
INITIAL={"private":True,"local":"off","retention":7,"photo":False,"video":"off","remote":"skeleton"}


def consent(parent,title,message,action):
    dialog=QMessageBox(QMessageBox.Warning,title,message,parent=parent)
    dialog.setTextFormat(Qt.PlainText)
    yes=dialog.addButton(action,QMessageBox.AcceptRole)
    no=dialog.addButton("Отмена",QMessageBox.RejectRole)
    dialog.setDefaultButton(no)
    dialog.setEscapeButton(no)
    dialog.exec()
    return dialog.clickedButton() is yes


def enabled(combo,key,state):
    item=combo.model().item(combo.findData(key))
    if item is not None:
        item.setEnabled(state)


class Policy(QObject):
    changed=Signal(object)
    def __init__(self,owner):
        super().__init__(owner)
        self.owner=owner
        self.current=INITIAL.copy()
        self.pending=0
        self.version=0

    def request(self):
        if self.pending:
            return
        version=self.version
        def read(journal):
            from incident_media import policy
            return dict(policy(journal))
        def ready(data):
            if version==self.version and not self.pending:
                self.publish(data)
        self.owner.jobs.sql(read,ready)

    def publish(self,data):
        self.current=INITIAL|data
        self.changed.emit(self.current)

    def change(self,after=None,**changes):
        def commit(journal):
            from incident_media import configure
            from notify import cancel_disallowed
            state=configure(journal,**changes)
            cancel_disallowed(journal)
            return dict(state)
        self.version+=1
        self.pending+=1
        def done(data):
            self.pending-=1
            if not self.pending:
                self.publish(data)
            if after:
                after()
        def failed(message):
            self.pending-=1
            if changes.get("private") is True:
                self.owner.stop_camera()
            self.owner.error(message)
            self.publish(self.current)
            self.request()
        self.owner.jobs.sql(commit,done,failed)


class LocalControls(QWidget):
    def __init__(self,app):
        super().__init__()
        self.app=app
        self.policy=app.media
        box=layout(self,vertical=True,gap=7)
        box.addWidget(label("Сохранять происшествия",16,INK,"medium"))
        self.mode=Combo(LOCAL)
        self.mode.setAccessibleName("Сохранять происшествия")
        self.retention=Combo(KEEP)
        self.retention.setAccessibleName("Срок хранения записей")
        box.addWidget(self.mode)
        box.addWidget(label("Срок хранения записей",13,TEXT))
        box.addWidget(self.retention)
        self.status=label("",13,TEXT,wrap=True)
        box.addWidget(self.status)
        self.policy.changed.connect(self.sync)
        self.mode.activated.connect(self.select)
        self.retention.activated.connect(lambda _:self.set_retention())
        self.sync(self.policy.current)

    def sync(self,state):
        self.mode.choose(state["local"])
        self.retention.choose(state["retention"])
        persistent=str(self.app.args.db)!=":memory:"
        self.mode.setEnabled(persistent)
        enabled(self.mode,"original",not state["private"])
        self.retention.setEnabled(persistent and state["local"]!="off")
        privacy=(" В приватном режиме доступен только скелет." if state["private"] else "")
        if state["local"]=="off":
            msg="Запись выключена. При включении сохраняется фрагмент до 5 с перед сигналом и до 10 с после него."
        else:
            msg="Сохраняется только фрагмент. Начало и конец могут быть короче при нехватке кадров."
        if not persistent:
            msg="Для сохранения фрагментов требуется постоянный журнал."
        self.status.setText(msg+privacy)

    def set_retention(self):
        days=self.retention.currentData()
        previous=self.policy.current["retention"]
        if days and (not previous or days<previous):
            if not consent(self,"Сократить срок хранения?",
                           "Срок применяется и к прежним фрагментам FallGuard. Просроченные записи будут удалены. "
                           "История происшествий и исходные файлы сохранятся.","Изменить срок"):
                self.retention.choose(previous)
                return
        self.policy.change(retention=days)

    def select(self,*_):
        mode=self.mode.currentData()
        state=self.policy.current
        changes={"local":mode}
        if mode=="original" and state["local"]!="original":
            if state["private"] or not consent(self,"Запись исходного видео",
                "В записи могут быть видны лица и помещение. Подтвердите согласие людей на локальное "
                "сохранение исходного видео. Разрешение на передачу устанавливается отдельно.",
                "Согласие получено, сохранять"):
                self.sync(state)
                return
            changes["consent_local"]=True
        if mode=="off" and state["video"]!="off":
            changes["video"]="off"
            self.app.notice("Передача новых клипов выключена вместе с записью.")
        self.policy.change(**changes)


class RemoteControls(QWidget):
    def __init__(self,app):
        super().__init__()
        self.app=app
        self.policy=app.media
        self.linked=False
        self.receiver="Нет привязки"
        box=layout(self,vertical=True,gap=7)
        self.target=label("",14,DEEP,"medium",wrap=True)
        box.addWidget(self.target)
        box.addWidget(label("Разрешённое содержимое",13,DIM))
        self.content=Combo(REMOTE)
        self.content.setAccessibleName("Содержимое для Telegram")
        box.addWidget(self.content)
        self.photo=QCheckBox("Отправлять снимок сразу")
        box.addWidget(self.photo)
        box.addWidget(label("Видео происшествия",14,INK,"medium"))
        self.video=Combo(SEND)
        self.video.setAccessibleName("Видео происшествия")
        box.addWidget(self.video)
        self.status=label("",13,TEXT,wrap=True)
        box.addWidget(self.status)
        self.photo.clicked.connect(lambda active:self.configure("photo",active))
        self.video.activated.connect(lambda _:self.configure("video",self.video.currentData()))
        self.content.activated.connect(lambda _:self.configure("remote",self.content.currentData()))
        self.policy.changed.connect(self.sync)
        self.sync(self.policy.current)

    def recipient(self,data):
        self.linked=bool(data["connected"] and not self.app.jobs.simulation)
        self.receiver=data.get("recipient") or "Нет привязки"
        self.sync(self.policy.current)

    def sync(self,state):
        self.target.setText("Получатель   /   "+self.receiver)
        self.content.choose(state["remote"])
        self.content.setEnabled(self.linked)
        enabled(self.content,"original",not state["private"])
        self.photo.setChecked(state["photo"])
        self.photo.setEnabled(self.linked)
        self.video.choose(state["video"])
        self.video.setEnabled(self.linked and state["local"]!="off")
        msg=("Снимок привязан к первому сигналу и не включает запись на диск. "
             "Клипы доступны после включения «Сохранять происшествия» в настройках.")
        if state["local"]!="off":
            allowed="только скелет" if "skeleton" in (state["local"],state["remote"]) or state["private"] else "исходное видео"
            msg=f"В клипе доступно {allowed}. Для режима «По запросу» владелец нажимает кнопку в сообщении."
        if state["private"]:
            msg+=" Включена приватность."
        self.status.setText(msg)

    def configure(self,name,value):
        state=self.policy.current
        if not self.linked:
            self.sync(state)
            return
        options={name:value}
        if name=="remote" and value=="original" and state["remote"]!="original":
            if state["private"] or not consent(self,"Передача исходных изображений",
                "Отправляемые изображения могут содержать лица и помещение. Требуется отдельное "
                "согласие на передачу в привязанный личный чат. Подтверждение относится к снимкам "
                "и разрешённым клипам. Текущие переключатели отправки сохранятся.",
                "Согласие получено, разрешить"):
                self.sync(state)
                return
            options["consent_remote"]=True
        self.policy.change(**options)
