"""Шкала происшествий и разметка оператора. Прогнозы не изменяются метками."""

from PySide6.QtCore import Qt, QRectF, QSize, QDate
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFileDialog, QFrame, QHeaderView,
                               QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QScrollArea,
                               QStyledItemDelegate, QStyle, QTableWidget, QTableWidgetItem, QWidget)
from design import (BLUE, CENTER, CYAN, DEEP, DIM, GOLD, ICE, INK, LEFT, LINE, MUTED, RED, RIGHT,
                    SKY, SNOW, TEXT, WHITE, Button, Combo, Page, alpha, block, brackets,
                    dec, draw_text, font, glyph, label, layout, poly, rule, timecode)
from journal import ANNOTATIONS, EVENTS, MARKS, ORIGINS, REVIEWS
from ui_policy import consent
from ui_recording import ClipDialog

LIFE = {"open": "Ожидает решения", "ack": "В работе", "resolved": "Закрыто", "false": "Отклонено"}
LIFE_COLOR = {"open": "#BD302E", "ack": "#006B99", "resolved": "#007F66", "false": "#576A7E"}
SOURCE_ICON = {"camera":"camera", "demo":"clip", "upload":"file", "test":"diag",
               "synthetic":"diag","legacy":"clock"}


def sheet(headers):
    w=QTableWidget(0,len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.setSelectionMode(QAbstractItemView.SingleSelection)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    w.horizontalHeader().setDefaultAlignment(Qt.AlignLeft|Qt.AlignVCenter)
    w.horizontalHeader().setMinimumSectionSize(82)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(43)
    w.setAlternatingRowColors(True)
    w.setShowGrid(False)
    w.setFocusPolicy(Qt.StrongFocus)
    return w


def put(view, index, cells):
    if view.rowCount()<=index:
        view.insertRow(index)
    for col,text in enumerate(cells):
        item=QTableWidgetItem(str(text))
        item.setToolTip(str(text))
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        view.setItem(index,col,item)


def scroll(parent_layout):
    area=QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    child=QWidget()
    child.setObjectName("content")
    child.setStyleSheet("QWidget#content {background:#fff}")
    area.setWidget(child)
    parent_layout.addWidget(area,1)
    return layout(child,vertical=True,pad=20,gap=10)


def source_filter(all_types=True):
    values=dict(ORIGINS)
    values["legacy"]="Архив"
    return Combo(({"":"Все источники"} if all_types else {}) | values)


class IncidentRows(QStyledItemDelegate):
    def sizeHint(self,option,index):
        return QSize(500,85)

    def paint(self,p,option,index):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r=index.data(Qt.UserRole)
        rect=option.rect
        p.setClipRect(rect)
        p.translate(rect.topLeft())
        w,h=rect.width(),rect.height()
        key=r["lifecycle"]
        selected=bool(option.state & QStyle.State_Selected)
        low=bool(r.get("kind")=="low")
        color="#8C5300" if low and key=="open" else LIFE_COLOR[key]
        p.fillRect(0,0,w,h,QColor("#E3F4FC" if selected else WHITE))
        p.fillRect(25,0,1,h,QColor(LINE))
        p.fillRect(46,h-1,w-62,1,QColor(LINE))
        p.setBrush(QColor(color) if key=="open" else QColor(WHITE))
        p.setPen(QPen(QColor(color),1.6))
        p.drawPolygon(poly(19,23,25,17,31,23,25,29))
        draw_text(p,QRectF(47,10,75,25),"№ "+str(r["id"]),15,INK,"medium")
        draw_text(p,QRectF(113,10,142,25),r["created"][:19].replace("T"," "),13,DIM,"mono")
        glyph(p,SOURCE_ICON.get(r["origin"],"clock"),267,13,17,DEEP)
        draw_text(p,QRectF(292,10,w-314,25),ORIGINS[r["origin"]],14,DEEP,"medium")
        draw_text(p,QRectF(47,36,w*.3-4,23),r["source"],14,INK,"medium")
        draw_text(p,QRectF(47,57,w*.3-4,20),timecode(r["first_ms"]),13,DIM,"mono")
        x=47+w*.3
        title=EVENTS["low"] if low else EVENTS[r["state"]]
        draw_text(p,QRectF(x,36,w*.32,23),title,14,"#814E00" if low else INK,"medium" if low else "normal")
        draw_text(p,QRectF(x,57,w*.32,20),r["delivery"],13,DEEP)
        x+=w*.32
        draw_text(p,QRectF(x,36,w-x-24,23),LIFE[key],14,color,"medium")
        draw_text(p,QRectF(x,57,w-x-24,20),MARKS.get(r["mark"],"Без отметки"),13,DIM)
        glyph(p,"right",w-22,39,15,DEEP)
        if selected:
            brackets(p,QRectF(2,2,w-4,h-4),BLUE,10,1.5)
            p.fillRect(0,4,3,h-8,QColor(BLUE))
        p.restore()


class History(Page):
    def __init__(self, app):
        super().__init__(2,"Происшествия","Время регистрации указано по местным часам. Под источником показан момент первой тревоги.")
        self.app=app
        self.key=None
        self.pending=None
        self.orig=source_filter()
        self.status=Combo({"":"Все состояния","open":"Ожидает решения",**MARKS,**EVENTS})
        self.status.setMinimumContentsLength(12)
        self.status.setSizeAdjustPolicy(Combo.AdjustToMinimumContentsLengthWithIcon)
        self.date=QLineEdit()
        self.date.setPlaceholderText("ГГГГ-ММ-ДД")
        self.date.setFixedSize(126,38)
        self.date.setMaxLength(10)
        self.date.setToolTip("Дата регистрации по местному времени")
        self.date.returnPressed.connect(self.apply)
        line=layout(gap=7)
        self.col.addLayout(line)
        for w in (self.orig,self.status,self.date,Button("",self.apply,"check",hint="Применить фильтр"),
                  Button("",self.reset,"refresh",hint="Сбросить фильтры")):
            line.addWidget(w)
        line.addStretch()
        line.addWidget(Button("Метки",lambda:app.go(9),"mark"))
        line.addWidget(Button("CSV",self.export,"download","primary",hint="Экспорт текущей выборки"))
        self.orig.currentIndexChanged.connect(self.apply)
        self.status.currentIndexChanged.connect(self.apply)
        self.table=QListWidget()
        self.table.setItemDelegate(IncidentRows(self.table))
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.setStyleSheet("QListWidget {background:#fff; border:0; outline:none}")
        self.table.setUniformItemSizes(True)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.itemSelectionChanged.connect(self.select)
        self.table.itemDoubleClicked.connect(lambda *_: self.details())
        self.table.itemActivated.connect(lambda *_: self.details())
        self.col.addWidget(self.table,1)
        self.empty=label("Нет записей по заданному условию",20,TEXT,"thin")
        self.empty.setAlignment(CENTER)
        self.col.addWidget(self.empty,1)
        line=layout(gap=8)
        self.col.addLayout(line)
        self.summary=label("",14,DIM)
        line.addWidget(self.summary)
        line.addStretch()
        self.commands=[]
        for code, text in MARKS.items():
            action=Button("Принять" if code=="ack" else text, lambda c=code:self.mark(c))
            self.commands.append((code,action))
            line.addWidget(action)
        self.view=Button("Подробнее",self.details,"right","primary")
        line.addWidget(self.view)
        self.applied=("","","")
        self.rows=None
        self.version=0

    def apply(self,*_):
        value=self.date.text().strip()
        if value and not QDate.fromString(value,"yyyy-MM-dd").isValid():
            self.app.notice("Укажите дату в формате ГГГГ-ММ-ДД или очистите поле.")
            return
        self.applied=(self.date.text().strip(),self.status.currentData(),self.orig.currentData())
        self.rows=None
        self.refresh()

    def reset(self):
        for w in (self.orig,self.status):
            w.blockSignals(True)
            w.setCurrentIndex(0)
            w.blockSignals(False)
        self.date.clear()
        self.apply()

    def refresh(self):
        self.version+=1
        version=self.version
        filters=self.applied
        def display(rows):
            if version!=self.version or rows==self.rows:
                return
            self.rows=rows
            keep=self.key
            self.table.blockSignals(True)
            self.table.clear()
            preserved=0
            for i,row in enumerate(rows):
                item=QListWidgetItem()
                item.setData(Qt.UserRole,row)
                item.setToolTip(f"{row['source']} · {LIFE[row['lifecycle']]} · {row['delivery']}")
                self.table.addItem(item)
                if row["id"]==keep:
                    preserved=i
            self.table.blockSignals(False)
            self.table.setVisible(bool(rows))
            self.empty.setVisible(not rows)
            self.summary.setText(f"Записей   {len(rows)}")
            if rows:
                self.table.setCurrentRow(preserved)
            self.select()
        self.app.jobs.sql(lambda db:[dict(r) for r in db.entries(*filters)],display)

    def select(self):
        item=self.table.currentItem()
        row=item.data(Qt.UserRole) if item else None
        self.key=row["id"] if row else None
        for code,btn in self.commands:
            btn.setEnabled(bool(row and row["mark"]!=code))
        self.view.setEnabled(bool(self.key))

    def details(self):
        if self.key is not None:
            self.app.history(self.key)

    def mark(self,code):
        if self.key:
            self.app.mark(self.key,code)

    def export(self):
        path=QFileDialog.getSaveFileName(self,"Экспорт журнала","Происшествия.csv","Таблица (*.csv)")[0]
        if path:
            filters=self.applied
            self.app.jobs.sql(lambda db:db.export_csv(path,*filters),
                              lambda n:self.app.notice(f"Сохранено записей • {n}"))


class Details(Page):
    def __init__(self,app):
        super().__init__(2,"Выбранное происшествие","Здесь показана выбранная запись журнала. Текущее наблюдение доступно в «Мониторинге».")
        self.app,self.key=app,None
        line=layout(gap=8)
        self.col.addLayout(line)
        line.addWidget(Button("Журнал",lambda:app.go(1),"left"))
        line.addStretch()
        self.jump=Button("К событию",self.seek,"mark")
        self.note=Button("Метка",self.annotate,"annotate")
        self.why=Button("Почему сработало?",lambda:app.explain(self.key),"info")
        line.addWidget(self.why)
        line.addWidget(self.jump)
        line.addWidget(self.note)
        body=layout(gap=14)
        self.col.addLayout(body,1)
        aside=scroll(body)
        aside.parentWidget().setMinimumHeight(430)
        body.itemAt(0).widget().setFixedWidth(290)
        self.title=label("",21,INK,"thin",wrap=True)
        self.when=label("",15,TEXT,"mono")
        self.origin=label("",14,DEEP,"medium")
        self.lifecycle=label("",16,INK,"medium")
        self.status=label("",14,TEXT,wrap=True)
        for w in (self.title,self.when,self.origin,rule(),self.lifecycle,self.status):
            aside.addWidget(w)
        aside.addWidget(rule())
        self.local=label("",14,DEEP,"medium",wrap=True)
        self.explanation=label("",13,TEXT,wrap=True)
        self.image=label()
        self.image.setAlignment(Qt.AlignLeft)
        self.image.hide()
        for w in (self.local,self.explanation,self.image):
            aside.addWidget(w)
        aside.addStretch()
        self.log_box=scroll(body)
        self.log_box.addStretch()
        self.cmd=[]
        actions=layout(gap=8)
        self.col.addLayout(actions)
        self.play=Button("Просмотреть запись",self.play_clip,"play","primary")
        self.delete=Button("",self.delete_clip,"close","danger",hint="Удалить только локальную запись происшествия")
        for widget in (self.play,self.delete):
            actions.addWidget(widget)
            widget.setEnabled(False)
        actions.addStretch()
        for code,text in MARKS.items():
            btn=Button("Принять" if code=="ack" else text,lambda c=code:app.mark(self.key,c),
                       kind="primary" if code=="ack" else "light")
            self.cmd.append((btn,code))
            actions.addWidget(btn)
        self.snapshot=None
        self.viewer=None
        self.thumb_key=None
        self.media_info=None
        self.app.media.changed.connect(self.apply_policy)

    def apply_policy(self,state):
        if self.media_info and self.media_info["content"]=="original" and (state["private"] or state["local"]!="original"):
            self.image.clear()
            self.image.hide()
            self.play.setEnabled(False)
            self.thumb_key=None

    def select_record(self,key):
        if self.key!=key:
            self.image.clear()
            self.image.hide()
            self.media_info=self.thumb_key=self.snapshot=None
            self.local.setText("Проверка записи…")
            self.explanation.clear()
            self.play.setEnabled(False)
            self.delete.setEnabled(False)
            self.jump.setEnabled(False)
            self.note.setEnabled(False)
            for b,_ in self.cmd:
                b.setEnabled(False)
        self.key=key

    def play_clip(self):
        if self.play.isEnabled():
            self.viewer=ClipDialog(self.app,self.key)
            self.viewer.open()

    def delete_clip(self):
        key=self.key
        if not self.delete.isEnabled() or not consent(self,"Удаление записи",
               f"Удалить локальный фрагмент происшествия № {key}? "
               "Запись журнала, решения и исходный видеофайл сохранятся. Удаление необратимо.",
               "Удалить фрагмент"):
            return
        def remove(db):
            from incident_media import delete
            return delete(db,key,confirmed=True)
        def done(_):
            self.app.notice("Фрагмент удалён. История сохранена.")
            self.refresh()
        self.app.jobs.sql(remove,done)

    def show_local(self,key,info):
        self.media_info=info
        self.local.setText("Локальная запись   /   "+info["label"])
        self.play.setEnabled(info["available"])
        self.delete.setEnabled(info["can_delete"])
        self.explanation.setText(info["reason"] or (
            f"Длительность  {timecode(info['duration_ms'])}" if info["available"] else ""))
        if not info["available"]:
            self.image.hide()
            self.image.clear()
            self.thumb_key=None
        elif self.thumb_key!=key:
            self.thumb_key=key
            def preview(db):
                from incident_media import thumbnail
                return thumbnail(db,key)
            def show(data):
                if key!=self.thumb_key or not data:
                    return
                if info["content"]=="original" and self.app.monitor.mode=="privacy":
                    return
                image=QPixmap()
                if image.loadFromData(data):
                    self.image.setPixmap(image.scaled(202,111,Qt.KeepAspectRatio,Qt.SmoothTransformation))
                    self.image.show()
            self.app.jobs.sql(preview,show)

    def seek(self):
        self.app.go(0)
        self.app.seek(self.row["first_ms"])

    def annotate(self):
        self.app.annotate(self.row)

    def refresh(self):
        key=self.key
        if key is None:
            return

        def query(db):
            from incident_media import info
            from notify import delivery_states
            row=next((dict(r) for r in db.entries() if r["id"]==key),None)
            return (row,list(map(dict,db.history(key))),list(map(dict,db.notifications(key))),
                    info(db,key),delivery_states(db.db,key))

        def present(data):
            if key!=self.key or data==self.snapshot or data[0] is None:
                return
            self.snapshot=data
            row,steps,sends,media,deliveries=data
            self.row=row
            self.note.setEnabled(True)
            self.show_local(key,media)
            low=row.get("kind")=="low"
            self.title.setText(f"Предупреждение № {key}" if low else f"Происшествие № {key}")
            self.title.setStyleSheet("color:#875300" if low else "color:"+INK)
            self.when.setText(row["created"][:19].replace("T"," "))
            self.origin.setText(ORIGINS[row["origin"]]+f"  /  Сеанс № {row['run_id']}")
            self.lifecycle.setText(LIFE[row["lifecycle"]])
            self.lifecycle.setStyleSheet("color:"+("#875300" if low and not row["mark"] else LIFE_COLOR[row["lifecycle"]]))
            self.status.setText(f"{EVENTS[row['state']]}\nРешение   /   {MARKS.get(row['mark'],'Без отметки')}"
                                f"\nТекст   /   {row['delivery']}")
            # В компактном окне правая и левая области прокручиваются независимо.
            # Qt может занизить размер многострочной подписи до переноса слов.
            for block_text in (self.title,self.status,self.local,self.explanation):
                block_text.setMinimumHeight(
                    max(0,block_text.heightForWidth(239))+2 if block_text.text() else 0)
            self.jump.setEnabled(bool(self.app.session and self.app.session.file and
                                      self.app.session.run_id==row["run_id"]))
            self.jump.setToolTip("Переход доступен, пока открыт файл этого происшествия")
            for btn,code in self.cmd:
                btn.setEnabled(row["mark"]!=code)
            while self.log_box.count()>1:
                self.log_box.takeAt(0).widget().deleteLater()
            def add(text, color=TEXT, sz=15, face="normal"):
                self.log_box.insertWidget(self.log_box.count()-1,label(text,sz,color,face,wrap=True))
            add(row["source"],INK,19,"medium")
            if row.get("low_ms") is not None:
                from journal_low import duration_text,LOW_MESSAGE
                mode="Демонстрационный" if row["low_demo"] else "Экспериментальный"
                if low:
                    add(LOW_MESSAGE,"#875300",16,"medium")
                elif row["low_at_ms"]<row["first_ms"]:
                    add("После предупреждения о низкой позе обнаружен переход падения.",LIFE_COLOR["open"])
                else:
                    add("Низкая поза отмечена как уточнение исходного сигнала.",TEXT)
                add(f"Подтверждённое время   /   {duration_text(row['low_ms'])}    ·    "
                    f"{mode} порог   /   {duration_text(row['low_threshold_ms'])}",TEXT,14)
            for s in steps:
                if s["code"] in EVENTS:
                    add(f"◇    {timecode(s['video_ms'])}    /    {EVENTS[s['code']]}",DEEP,15,"medium")
                else:
                    origin="Telegram" if s["origin"]=="telegram" else "Оператор"
                    add(f"◇    {s['created'][11:19]}    /    {origin}  •  {MARKS[s['code']]}")
            self.log_box.insertWidget(self.log_box.count()-1,rule())
            add("Доставка уведомлений",INK,16,"medium")
            for s in sends:
                message=EVENTS.get(s["code"],"Проверка канала")
                add(f"{message}    /    {s['status']}    /    Попыток {s['attempts']}")
                if s["error"]:
                    add(s["error"],LIFE_COLOR["open"])
            if not sends:
                add("Для этого происшествия нет записей о доставке.")
            add("Снимок   /   "+deliveries["photo"])
            add("Видео   /   "+deliveries["video"])
            if media.get("reason"):
                add(media["reason"],TEXT,13)
        self.app.jobs.sql(query,present)


class AnnotationDialog(QDialog):
    def __init__(self,app,run,ms,key=None):
        super().__init__(app)
        self.setWindowTitle("FallGuard  /  Новая разметка")
        self.setModal(True)
        self.setFixedWidth(438)
        col=layout(self,vertical=True,pad=22,gap=12)
        col.addWidget(label("Метка оператора",24,INK,"thin"))
        col.addWidget(label(f"Сеанс № {run}    /    {timecode(ms)}",15,DEEP,"mono"))
        self.choice=Combo(ANNOTATIONS)
        self.choice.choose("confirmed" if key else "missed")
        col.addWidget(self.choice)
        field=QPlainTextEdit()
        field.setPlaceholderText("Краткий комментарий без личных данных")
        field.setMaximumHeight(80)
        col.addWidget(field)
        col.addWidget(label("Сохранится отдельная версия метки. Прогноз не изменится. "
                            "Обучение по этой записи не запустится.",13,DIM,wrap=True))
        line=layout()
        col.addLayout(line)
        def save():
            value=self.choice.currentData()
            note=field.toPlainText().strip()
            if len(note)>500:
                field.setPlaceholderText("До 500 знаков")
                field.setFocus()
                app.notice("Сократите комментарий до 500 знаков.")
                return
            def ready(n):
                app.notice(f"Метка № {n} сохранена. Требуется проверка.")
                app.refresh()
            app.jobs.sql(lambda db:db.annotate(run,int(ms),value,key,note),ready)
            self.accept()
        line.addWidget(Button("Отмена",self.reject))
        line.addWidget(Button("Сохранить",save,"check","primary"))


class Annotations(Page):
    def __init__(self,app):
        super().__init__(2,"Метки оператора","Проверка разметки создаёт новую редакцию. Автоматического переобучения нет.")
        self.app=app
        line=layout()
        self.col.addLayout(line)
        line.addWidget(Button("Происшествия",lambda:app.go(1),"left"))
        self.mode=Combo({0:"Актуальные метки",1:"Все редакции"})
        self.mode.currentIndexChanged.connect(lambda _:self.refresh())
        line.addWidget(self.mode)
        line.addStretch()
        line.addWidget(Button("Экспорт",self.export,"download","primary"))
        self.table=sheet(["Сеанс","Момент","Действие","Редакция","Проверка"])
        self.col.addWidget(self.table,1)
        self.table.itemSelectionChanged.connect(self.select)
        self.note=label("",14,TEXT,wrap=True)
        self.note.setMaximumHeight(45)
        self.col.addWidget(self.note)
        line=layout(gap=8)
        self.col.addLayout(line)
        line.addStretch()
        self.accept=Button("Проверено",lambda:self.review(True),"check","primary")
        self.decline=Button("Отклонить",lambda:self.review(False),"close")
        line.addWidget(self.decline)
        line.addWidget(self.accept)
        self.rows=[]
        self.select()

    def select(self):
        i=self.table.currentRow()
        self.chosen=self.rows[i] if 0<=i<len(self.rows) else None
        if self.chosen:
            note=self.chosen["note"] or "Комментария нет"
            self.note.setText(note[:125]+("…" if len(note)>125 else ""))
            self.note.setToolTip(note)
        else:
            self.note.setText("Откройте запись и поставьте метку кнопкой с карандашом или клавишей M.")
        for b in (self.accept,self.decline):
            b.setEnabled(bool(self.chosen and not self.mode.currentData()))

    def refresh(self):
        history=bool(self.mode.currentData())
        def ready(rows):
            if history!=bool(self.mode.currentData()) or self.rows==rows:
                return
            self.rows=rows
            self.table.setRowCount(0)
            for i,r in enumerate(rows):
                put(self.table,i,[r["run_id"],timecode(r["ms"]),ANNOTATIONS[r["label"]],
                                  r["revision"],REVIEWS[r["review"]]])
            if rows:
                self.table.selectRow(0)
            self.select()
        self.app.jobs.sql(lambda db:list(map(dict,db.annotations(history=history))),ready)

    def review(self,accepted):
        if self.chosen:
            key=self.chosen["id"]
            self.app.jobs.sql(lambda db:db.review_annotation(key,accepted),
                              lambda _:self.app.refresh())

    def export(self):
        path=QFileDialog.getSaveFileName(self,"Экспорт всех редакций","Разметка.json",
                                        "Разметка (*.json);;Таблица (*.csv)")[0]
        if path:
            self.app.jobs.sql(lambda db:db.export_annotations(path),
                              lambda n:self.app.notice(f"Сохранено редакций • {n}"))
