"""Разделы аналитики, каталога, камеры, настроек, диагностики и пакетной обработки."""

from collections import Counter
import math
from pathlib import Path
import sys
import threading
from PySide6.QtCore import Qt, QPointF, QRectF, QUrl
from PySide6.QtGui import QColor, QPen, QPainter, QIntValidator, QPainterPath
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFrame, QLineEdit, QProgressBar,
                               QSizePolicy, QHeaderView, QWidget)

from design import (BLUE, CENTER, CYAN, DEEP, DIM, GOLD, ICE, INK, LEFT, LINE, MUTED, RED, RIGHT,
                    SKY, SNOW, TEXT, WHITE, Button, Combo, MODES, Page, alpha, block, brackets,
                    dec, draw_text, font, glyph, label, layout, poly, rule, timecode)
from ui_history import sheet, put, scroll, source_filter


class Overview(QWidget):
    def __init__(self):
        super().__init__()
        self.stats=None
        self.setMinimumSize(420,247)

    def paintEvent(self,e):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r=QRectF(self.rect())
        p.fillRect(r,QColor(WHITE))
        if not self.stats:
            draw_text(p,r,"Получение данных…",18,DIM,"thin",CENTER)
            return
        stats,metrics,counts,labels=self.stats
        w,h=self.width(),self.height()
        narrow=h<350 or w<870
        fields=(("Сигналы падения",str(stats["falls"]),DEEP),
                ("Низкая поза",str(stats["low"]),"#895100"),
                ("Подтверждённые",str(labels),DEEP),
                ("Ложные тревоги",str(stats["false"]),"#af3c37"),
                ("Без решения",str(stats["open"]),DEEP))
        k=75 if narrow else 108
        cw=w/len(fields)
        for i,(name,value,color) in enumerate(fields):
            x=i*cw
            if i:
                p.fillRect(QRectF(x,13,1,k-24),QColor(LINE))
            draw_text(p,QRectF(x+14,10,cw-17,22),name,13 if narrow else 14,TEXT)
            draw_text(p,QRectF(x+17,28,cw-32,k-28),value,32 if narrow else 42,color,"display")
        p.fillRect(15,k,w-30,1,QColor(LINE))
        bottom=54 if narrow else 68
        y=k+10
        draw_text(p,QRectF(16,y,w-216,23),"Сигналы по часам регистрации",16,INK,"medium")
        draw_text(p,QRectF(w-223,y,207,23),f"Всего событий    {stats['total']}",14,TEXT,align=RIGHT)
        start=k+45
        end=h-bottom-32
        if sum(counts.values()):
            max_count=max(counts.values())
            n=min(4,max_count)
            step=math.ceil(max_count/n)
            top=n*step
            x0,x1=50,w-33
            for i in range(n+1):
                line=end-max(5,end-start)*i/n
                p.setPen(QPen(QColor(LINE),1,Qt.DotLine))
                p.drawLine(QPointF(x0,line),QPointF(x1,line))
                draw_text(p,QRectF(6,line-9,32,18),i*step,12,DIM,"mono",RIGHT)
            points=[]
            for i in range(24):
                x=x0+(x1-x0)*i/23
                y=end-(end-start)*counts.get(i,0)/top
                points.append(QPointF(x,y))
                if i%2==0 or i==23:
                    draw_text(p,QRectF(x-19,end+6,38,19),f"{i:02d}",12,TEXT,"mono",CENTER)
            path=QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            p.strokePath(path,QPen(QColor("#007FBC"),2))
            p.setPen(QPen(QColor("#007FBC"),1.4))
            p.setBrush(QColor(WHITE))
            for point in points:
                p.drawEllipse(point,3,3)
        else:
            draw_text(p,QRectF(20,start,w-40,max(28,end-start)),"В выбранной группе нет зарегистрированных сигналов",
                      16,DIM,"thin",CENTER)
        values=(("Сеансы",str(metrics["runs"])),("Измерения",str(metrics["frames"])),
                ("Позы доступны",dec(100*metrics["known"]/metrics["frames"])+" %" if metrics["frames"] else "—"),
                ("Анализ, кадр/с",dec(metrics["fps"])))
        p.fillRect(0,h-bottom,w,bottom,QColor(ICE))
        cw=w/len(values)
        for i,(name,value) in enumerate(values):
            x=i*cw
            draw_text(p,QRectF(x+16,h-bottom+4,cw-22,20),name,13,TEXT)
            draw_text(p,QRectF(x+16,h-bottom+22,cw-22,bottom-26),value,19,DEEP,"mono")


class Analytics(Page):
    def __init__(self,app):
        super().__init__(3,"Аналитика","Сводка по журналу. Оценка качества алгоритма на тестовых наборах ведётся отдельно.")
        self.app=app
        line=layout()
        self.col.addLayout(line)
        self.origin=source_filter(False)
        self.origin.currentIndexChanged.connect(lambda _: self.refresh())
        line.addWidget(self.origin)
        line.addStretch()
        line.addWidget(Button("Обновить",self.refresh,"refresh"))
        line.addWidget(Button("Анализ папки",lambda:app.go(8),"folder","primary"))
        self.overview=Overview()
        self.col.addWidget(self.overview,1)
        self.col.addWidget(label("Низкая поза учитывается отдельно до сигнала падения. "
                                 "Подтверждение требует проверенной метки. Принятие сигнала — решение оператора.",
                                 13,TEXT,wrap=True))

    def refresh(self):
        origin=self.origin.currentData()
        def query(db):
            data=db.entries(origin=origin)
            ids={r["id"] for r in data if r["kind"]=="alert"}
            confirmed={r["incident_id"] for r in db.annotations()
                       if r["review"]=="accepted" and r["label"]=="confirmed" and r["incident_id"] in ids}
            counts=Counter(int(r["created"][11:13]) for r in data)
            return db.stats(origin), db.metrics(origin), counts, len(confirmed)
        def done(data):
            if origin==self.origin.currentData():
                self.overview.stats=data
                self.overview.update()
        self.app.jobs.sql(query,done)


class People(Page):
    def __init__(self,app):
        super().__init__(4,"Наблюдаемые лица","Локальный справочник с условными записями. Личность по изображению не определяется.")
        self.app=app
        line=layout()
        self.col.addLayout(line)
        self.kind=Combo({"monitored_persons":"Наблюдаемые лица","responsible_contacts":"Ответственные лица"})
        self.kind.currentIndexChanged.connect(lambda _:self.refresh())
        line.addWidget(self.kind)
        line.addStretch()
        line.addWidget(Button("Камеры",lambda:app.go(4),"camera"))
        self.table=sheet(["№","Имя в справочнике","Связь","Примечание"])
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeToContents)
        self.col.addWidget(self.table,1)
        self.col.addWidget(label("Получатель уведомлений определяется отдельной привязкой в разделе «Уведомления».",14,TEXT,wrap=True))
        self.rows=None

    def refresh(self):
        index=self.kind.currentData()
        def query(db):
            contacts={r["id"]:r["name"] for r in db.directory("responsible_contacts")}
            return [(r["id"],r["name"],contacts.get(dict(r).get("contact_id"),"—"),r["note"])
                    for r in db.directory(index)]
        def show(rows):
            if index!=self.kind.currentData() or rows==self.rows:
                return
            self.rows=rows
            self.table.setRowCount(0)
            for i,r in enumerate(rows):
                put(self.table,i,r)
        self.app.jobs.sql(query,show)


class Cameras(Page):
    """Индекс OpenCV и профиль размещения не определяются по порядку списка PnP."""
    def __init__(self,app,idx):
        super().__init__(5,"Камеры","Выберите устройство и нажмите «Запустить». Обновление списка не включает съёмку.")
        self.app=app
        self.named={}
        self.chosen=None
        self.user_privacy=False
        top=layout(gap=8)
        self.col.addLayout(top)
        self.choice=Combo({"":"Выберите камеру","manual":"Указать номер вручную"})
        self.choice.setAccessibleName("Выберите камеру")
        self.choice.setMinimumContentsLength(17)
        self.choice.setSizeAdjustPolicy(Combo.AdjustToMinimumContentsLengthWithIcon)
        self.choice.activated.connect(lambda _:self.select())
        top.addWidget(self.choice,1)
        self.scan=Button("Обновить",self.search,"refresh")
        self.start=Button("Запустить",self.begin,"play","primary")
        self.stop=Button("Остановить",app.stop_camera,"stop","danger")
        self.retry=Button("Переподключить",self.begin,"restart")
        for b in (self.scan,self.start,self.stop,self.retry):
            top.addWidget(b)
        row=layout(gap=14)
        self.col.addLayout(row,1)
        left=scroll(row)
        left.addWidget(label("Подключение",19,INK,"medium"))
        self.status=label("Веб-камера выключена",15,DEEP,"medium",wrap=True)
        left.addWidget(self.status)
        self.devices=label("«Обновить» покажет доступные камеры. Встроенное и внешнее устройства могут иметь разные номера.",
                           14,TEXT,wrap=True)
        left.addWidget(self.devices)
        self.profile=label("",14,DEEP,"medium",wrap=True)
        self.profile.hide()
        left.addWidget(self.profile)
        self.auto=QCheckBox("Подключаться повторно при обрыве")
        self.auto.setToolTip("Доступно только при подтверждённом идентификаторе камеры.")
        self.auto.setEnabled(False)
        left.addWidget(self.auto)
        self.advanced=Button("Дополнительно",self.expand,"down")
        left.addWidget(self.advanced)
        self.options=QWidget()
        opt=layout(self.options,vertical=True,pad=0,gap=7)
        line=layout()
        opt.addLayout(line)
        number=label("Номер устройства",14,TEXT)
        line.addWidget(number,1)
        self.index=QLineEdit(str(idx))
        self.index.setAccessibleName("Номер устройства")
        self.index.setFixedSize(55,36)
        self.index.setValidator(QIntValidator(0,99,self.index))
        hint="0 — первая камера OpenCV, 1 — вторая, 2 — третья. Порядок устройств Windows может отличаться."
        self.index.setToolTip(hint)
        number.setToolTip(hint)
        self.index.textChanged.connect(self.manual)
        line.addWidget(self.index)
        opt.addWidget(label(hint,13,DIM,wrap=True))
        line=layout()
        opt.addLayout(line)
        line.addWidget(label("Тайм-аут, с   /   1–60",14,TEXT),1)
        self.timeout=QLineEdit("5")
        self.timeout.setValidator(QIntValidator(1,60,self.timeout))
        self.timeout.setAccessibleName("Тайм-аут обрыва в секундах")
        self.timeout.setFixedSize(55,36)
        line.addWidget(self.timeout)
        opt.addWidget(label("Новые параметры действуют со следующего запуска.",13,DIM,wrap=True))
        self.options.hide()
        left.addWidget(self.options)
        left.addStretch()
        right=scroll(row)
        right.addWidget(label("Изображение и сохранение",18,INK,"medium",wrap=True))
        self.private=QCheckBox("Режим приватности")
        self.private.setChecked(True)
        self.private.clicked.connect(self.set_private)
        right.addWidget(self.private)
        self.summary=label("",14,DEEP,"medium",wrap=True)
        right.addWidget(self.summary)
        right.addWidget(label("Для распознавания нужен исходный кадр в памяти. В приватном режиме на экране "
                              "виден только скелет. Для записи и передачи доступны только скелет или отключение.",
                              14,TEXT,wrap=True))
        right.addWidget(rule())
        right.addWidget(Button("Условия сохранения",lambda:app.go(6),"settings"))
        right.addWidget(Button("Уведомления Telegram",lambda:app.go(5),"send"))
        right.addStretch()
        self.col.addWidget(label("Переход между разделами не прерывает наблюдение. Для отключения выберите «Остановить».",
                                 13,TEXT,wrap=True))
        self.profiles=[]
        self.settings(app.media.current)
        app.media.changed.connect(self.settings)
        if getattr(app.args,"explicit_camera",False):
            self.manual(str(idx))
        self.assignment()

    def set_private(self,enabled):
        self.user_privacy=True
        self.app.set_mode("privacy" if enabled else "overlay")

    def settings(self,data):
        from ui_policy import LOCAL, SEND
        self.private.setChecked(data["private"])
        self.summary.setText("Запись   /   "+LOCAL[data["local"]]+
                             "\nСнимок в Telegram   /   "+("Разрешён" if data["photo"] else "Выкл.")+
                             "\nВидео в Telegram   /   "+SEND[data["video"]])

    def expand(self):
        self.options.setVisible(self.options.isHidden())
        self.advanced.setText("Скрыть дополнительные параметры" if not self.options.isHidden() else "Дополнительно")

    def manual(self,_):
        value=int(self.index.text()) if self.index.hasAcceptableInput() else None
        self.choice.setItemText(self.choice.findData("manual"),
                                f"Камера № {value}   /   вручную" if value is not None else "Указать номер вручную")
        self.choice.choose("manual")
        self.chosen=(value,None,None) if value is not None else None
        self.assignment()

    def select(self):
        value=self.choice.currentData()
        if value=="manual":
            self.manual(self.index.text())
            if self.options.isHidden():
                self.expand()
            self.index.setFocus()
            self.index.selectAll()
            return
        self.chosen=self.named.get(value)
        if self.chosen:
            self.index.blockSignals(True)
            self.index.setText(str(self.chosen[0]))
            self.index.blockSignals(False)
        self.assignment()

    def assignment(self):
        stable=bool(self.chosen and self.chosen[1])
        self.auto.setEnabled(stable)
        if not stable:
            self.auto.setChecked(False)
        self.profile.setVisible(False)
        if self.chosen:
            profile=next((name for idx,name in self.profiles if idx==self.chosen[0]),None)
            if profile and (len(self.profiles)>1 or profile!=f"Камера № {self.chosen[0]}"):
                self.profile.setText(f"Профиль камеры   /   {profile}\nНазвание места из журнала, отдельно от устройства.")
                self.profile.show()

    def search(self):
        self.scan.setEnabled(False)
        self.devices.setText("Получение списка без видеозахвата…")
        def read():
            from camera import devices
            return devices()
        self.app.jobs.work(read,self.populate,lambda _:self.populate([]))

    def populate(self,names):
        self.scan.setEnabled(True)
        saved=self.chosen[1] if self.chosen else None
        self.named={}
        self.choice.clear()
        self.choice.addItem("Выберите камеру","")
        hints=[]
        for device in names:
            idx=getattr(device,"index",None)
            stable=getattr(device,"device_id",None)
            if type(idx) is not int or not stable:
                hints.append(str(device))
                continue
            key=f"found-{len(self.named)}"
            self.named[key]=(idx,stable,str(device))
            self.choice.addItem(f"{device}   /   № {idx}",key)
            if saved and saved==stable:
                self.choice.choose(key)
        self.choice.addItem("Указать номер вручную","manual")
        self.select()
        if hints:
            self.devices.setText("Windows видит: "+", ".join(hints)+". Номер устройства не подтверждён. "
                                 "Укажите его вручную в разделе «Дополнительно».")
        elif self.named:
            self.devices.setText("Найдено устройств   /   "+str(len(self.named))+
                                 ". Повторное подключение доступно при устойчивом идентификаторе.")
        else:
            self.devices.setText("Камеры не найдены. Проверьте подключение или укажите номер вручную.")
        self.assignment()

    def begin(self):
        if not self.chosen:
            self.app.notice("Выберите камеру после обновления или укажите номер вручную.")
            return
        if not self.timeout.hasAcceptableInput():
            self.app.notice("Укажите тайм-аут от 1 до 60 секунд.")
            return
        index,uid,name=self.chosen
        self.app.begin("camera",index,device_id=uid,device_name=name,
                       auto_reconnect=bool(uid and self.auto.isChecked()),
                       timeout=int(self.timeout.text()),keep_privacy=self.user_privacy)
        self.user_privacy=False

    def refresh(self):
        s=self.app.session
        active=bool(s and s.camera and self.app.monitor.active)
        self.start.setEnabled(not active)
        self.stop.setEnabled(active)
        self.status.setText(f"{s.name}  ·  {self.app.monitor.state_text}" if active else
                            "Наблюдение прервано" if s and s.camera else "Веб-камера выключена")
        def done(rows):
            if rows!=self.profiles:
                self.profiles=rows
                self.assignment()
        self.app.jobs.sql(lambda db:[(r["device_index"],r["name"]) for r in db.directory("cameras")
                                     if r["device_index"] is not None],done)


class Settings(Page):
    def __init__(self,app):
        super().__init__(7,"Настройки","Изображение, локальная запись и передача в Telegram настраиваются отдельно.")
        self.app=app
        row=layout()
        self.col.addLayout(row,1)
        left=scroll(row)
        left.addWidget(label("Изображение",20,INK,"medium"))
        self.mode=Combo(MODES)
        self.mode.activated.connect(lambda _:app.set_mode(self.mode.currentData()))
        left.addWidget(self.mode)
        left.addWidget(label("«Только скелет» включает приватность. «Видео» показывает исходный кадр без наложений.",
                             13,TEXT,wrap=True))
        left.addWidget(rule())
        from ui_policy import LocalControls
        self.capture=LocalControls(app)
        left.addWidget(self.capture)
        left.addWidget(rule())
        self.low_options=LowControls(app)
        left.addWidget(self.low_options)
        left.addStretch()
        right=scroll(row)
        right.addWidget(label("Отображение",19,INK,"medium"))
        motion=QCheckBox("Сократить анимацию")
        motion.setChecked(bool(app.qt.property("reducedMotion")))
        motion.toggled.connect(lambda reduced:app.qt.setProperty("reducedMotion",reduced))
        right.addWidget(motion)
        self.dense=QCheckBox("Компактная навигация")
        self.dense.toggled.connect(app.compact)
        right.addWidget(self.dense)
        right.addWidget(rule())
        line=layout(gap=8)
        line.addWidget(label("Скорость видео",14,TEXT),1)
        self.rate=Combo({.25:"0,25×",.5:"0,5×",1.:"1×",1.5:"1,5×",2.:"2×",4.:"4×"})
        self.rate.setAccessibleName("Скорость воспроизведения видео")
        self.rate.activated.connect(lambda _:app.monitor.speed.choose(self.rate.currentData()))
        line.addWidget(self.rate)
        right.addLayout(line)
        right.addWidget(label("Управление",20,INK,"medium"))
        for keys,desc in [("Ctrl + O","Выбор видео"),("Пробел","Пауза и продолжение"),("←  /  →","Переход на 5 секунд"),
                          ("Alt + ←  /  →","Шаг на один кадр"),("Home","В начало"),("J  /  M","К тревоге  /  поставить метку"),
                          ("F11  /  Esc","Полный экран  /  выход")]:
            line=layout()
            right.addLayout(line)
            b=label(keys,14,DEEP,"mono")
            b.setFixedWidth(123)
            line.addWidget(b)
            line.addWidget(label(desc,14,TEXT,wrap=True),1)
        right.addStretch()
        actions=layout()
        self.col.addLayout(actions)
        actions.addStretch()
        actions.addWidget(Button("Настроить Telegram",lambda:app.go(5),"send","primary"))

    def refresh(self):
        self.mode.choose(self.app.monitor.mode)
        self.rate.choose(self.app.monitor.speed.currentData())
        self.low_options.refresh()


class LowControls(QWidget):
    """Порог относится к новому источнику. Экспериментальный пресет не хранится на диске."""
    def __init__(self,app):
        super().__init__()
        self.app=app
        self.loaded=self.dirty=self.busy=False
        col=layout(self,vertical=True,gap=6)
        col.addWidget(label("Длительная низкая поза",17,INK,"medium"))
        row=layout(gap=8)
        col.addLayout(row)
        row.addWidget(label("Порог, с",14,TEXT))
        self.seconds=QLineEdit("30")
        self.seconds.setAccessibleName("Порог предупреждения в секундах")
        self.seconds.setValidator(QIntValidator(10,300,self.seconds))
        self.seconds.setToolTip("Рабочий диапазон от 10 до 300 секунд. Исходное значение 30 секунд.")
        self.seconds.setFixedSize(72,36)
        self.seconds.textEdited.connect(self.edited)
        row.addWidget(self.seconds)
        row.addStretch()
        self.apply=Button("Применить",self.save,"check","primary",height=36)
        row.addWidget(self.apply)
        self.demo=QCheckBox("Демонстрация на 5 с, без отправки")
        self.demo.setToolTip("Действует только на предупреждение о низкой позе. Условия сигнала падения не меняются.")
        self.demo.clicked.connect(self.edited)
        col.addWidget(self.demo)
        self.status=label("",13,TEXT,wrap=True)
        col.addWidget(self.status)
        col.addWidget(label("Порог экспериментальный, 10–300 с. Изменения действуют с нового "
                            "сеанса и не задерживают тревогу о падении.",13,DIM,wrap=True))
        self.activate(False)

    def activate(self,allowed):
        self.seconds.setEnabled(allowed and not self.demo.isChecked())
        self.demo.setEnabled(allowed)
        self.apply.setEnabled(allowed)

    def edited(self,*_):
        self.dirty=True
        self.activate(self.loaded and not self.busy)
        self.status.setText("Нажмите «Применить», чтобы сохранить выбор.")

    def set_values(self,options):
        self.loaded=True
        self.seconds.setText(str(options["seconds"]))
        self.demo.setChecked(options["demo"])
        self.activate(True)
        text=("Показ на 5 с до закрытия приложения." if options["demo"] else
              f"Выбрано {options['seconds']} с. Отправка предупреждения "+
              ("разрешена при активном канале." if options["outbound"] else "выключена."))
        self.status.setText(text)

    def refresh(self):
        if self.busy or self.dirty or self.seconds.hasFocus():
            return
        def display(options):
            if not self.busy and not self.dirty and not self.seconds.hasFocus():
                self.set_values(options)
        self.app.jobs.sql(lambda db:db.low_options(),display)

    def save(self):
        if self.busy:
            return
        if not self.seconds.hasAcceptableInput():
            self.status.setText("Укажите целое число от 10 до 300 секунд.")
            self.demo.setChecked(False)
            self.activate(True)
            self.seconds.setFocus()
            return
        seconds=int(self.seconds.text())
        demo=self.demo.isChecked()
        self.busy=True
        self.activate(False)
        def write(db):
            return db.configure_low(seconds=seconds,demo=demo,outbound=db.low_options()["outbound"])
        def done(options):
            self.busy=self.dirty=False
            self.set_values(options)
            self.app.notice("Настройки действуют со следующего запуска источника.")
        def fail(message):
            self.busy=False
            self.activate(True)
            self.status.setText(message)
        self.app.jobs.sql(write,done,fail)


class Diagnostics(Page):
    EXAMPLES=(("adl-01","Бытовое движение"),("fall-01","Падение"),("fall-12","Переход в низкую позу"),
              ("fall-14","Короткий эпизод"))
    def __init__(self,app):
        super().__init__(8,"Диагностика","Проверка среды и демонстрационные записи. Результаты отделены от наблюдения с камеры.")
        self.app=app
        row=layout(gap=12)
        self.col.addLayout(row,1)
        left=scroll(row)
        left.addWidget(label("Примеры URFD",20,INK,"medium"))
        self.controls=[]
        for i,(stem,title) in enumerate(self.EXAMPLES,1):
            path=app.root/"input/video/URFD/demo"/(stem+".mp4")
            btn=Button(f"{i:02d}   /   {title}",lambda file=path,n=i:
                       app.begin("demo",file,example_title=f"Учебная запись {n:02d}"),"play")
            left.addWidget(btn)
            self.controls.append((path,btn))
        left.addWidget(label("Для запуска примера нужен локальный видеофайл из учебной выборки.",13,DIM,wrap=True))
        left.addStretch()
        right=scroll(row)
        right.addWidget(label("Локальная среда",20,INK,"medium"))
        self.result=label("Проверка…",14,TEXT,wrap=True)
        right.addWidget(self.result)
        right.addWidget(rule())
        right.addWidget(label("Проверка локальных файлов по SHA-256. Сеть и камера не используются.",
                              13,DIM,wrap=True))
        right.addWidget(Button("Проверить ещё раз",self.check,"refresh"))
        right.addStretch()
        row=layout()
        self.col.addLayout(row)
        row.addWidget(Button("Открыть другой пример",lambda:app.choose("demo"),"file","primary"))
        row.addStretch()
        row.addWidget(Button("Анализ папки",lambda:app.go(8),"folder","primary"))
        self.check()

    def check(self):
        self.result.setText("Проверка локальных компонентов…")
        paths=[path for path,_ in self.controls]
        def probe():
            return environment_report(),[p.is_file() for p in paths]
        def present(data):
            text,exists=data
            self.app.jobs.sql(lambda db:db.db.execute("PRAGMA quick_check").fetchone()[0],
                lambda state:self.result.setText(text+"\nЖурнал SQLite    /    "+
                                                  ("исправен" if state=="ok" else "ошибка проверки")))
            for good,(_,b) in zip(exists,self.controls):
                b.setEnabled(good)
                b.setToolTip("Открыть локальную запись" if good else "Пример пока отсутствует")
        self.app.jobs.work(probe,present,self.result.setText)


def environment_report():
    import hashlib
    import importlib.metadata
    import json
    from model import ROOT, FILES, HASHES

    def version(module):
        try:
            importlib.metadata.version(module)
            return "доступен"
        except importlib.metadata.PackageNotFoundError:
            return "не установлен"

    def verify(path, signature):
        if not path.is_file():
            return "нет файла"
        if not signature or hashlib.sha256(path.read_bytes()).hexdigest()!=signature:
            return "ошибка SHA-256"
        return "проверено"

    cfg=ROOT/"src/runtime_v4.json"
    try:
        profile=json.loads(cfg.read_text(encoding="utf-8")) if cfg.is_file() else {}
        if not isinstance(profile,dict):
            profile={}
        mode="гибридный" if profile.get("temporal") else "правила"
        config="Профиль анализа    /    "+(mode if cfg.is_file() else "встроенные правила")
    except (ValueError,OSError):
        config="Профиль анализа    /    ошибка чтения"
        profile={}
    venv=Path(sys.prefix).resolve()==(ROOT/".venv").resolve() and sys.prefix!=sys.base_prefix
    text=[f"Среда Python    /    {'активна' if venv else 'вне окружения проекта'}",
          f"Интерфейс Qt    /    {version('PySide6-Essentials')}",
          f"Чтение видео PyAV    /    {version('av')}",
          f"OpenCV    /    {version('opencv-contrib-python')}",
          f"MediaPipe    /    {version('mediapipe')}",
          f"ONNX Runtime    /    {version('onnxruntime')}",config,
          "MediaPipe Full    /    "+verify(FILES["full"],HASHES["full"])]
    if profile.get("temporal"):
        weights=ROOT/"models/temporal_active.npz"
        result=verify(weights,profile.get("sha256"))
        text.append("YOLO11n Pose    /    "+verify(FILES["yolo"],HASHES["yolo"]))
        text.append("Параметры классификатора    /    "+result)
        if result=="проверено":
            import numpy as np
            with np.load(weights,allow_pickle=False) as arrays:
                kinds={"lr":"Логистическая регрессия", "rf":"Случайный лес", "gb":"Градиентный бустинг"}
                kind=str(arrays["kind"])
                text.append(f"{kinds.get(kind,kind.upper())}    /    {int(arrays['window_ms'])} мс")
    return "\n".join(text)


class Batch(Page):
    def __init__(self,app):
        super().__init__(3,"Анализ папки","Анализируются видео непосредственно в выбранной папке. Тревоги не рассылаются, журнал не меняется.")
        self.app=app
        self.stop=None
        self.rows=[]
        self.folder=None
        line=layout()
        self.col.addLayout(line)
        line.addWidget(Button("Аналитика",lambda:app.go(2),"left"))
        self.info=label("Нет результатов",14,DIM)
        line.addWidget(self.info)
        line.addStretch()
        self.open=Button("Выбрать папку",self.choose,"folder","primary")
        self.cancel=Button("Остановить",self.abort,"stop")
        self.csv=Button("CSV",self.export,"download")
        for b in (self.open,self.cancel,self.csv):
            line.addWidget(b)
        self.table=sheet(["Файл","Длина","Результат","1-й сигнал","Тревог","Поза, %","Анализ, с"])
        self.table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self.selection)
        self.note=label("Данные появятся по мере обработки файлов.",14,TEXT,wrap=True)
        self.col.addWidget(self.table,1)
        self.col.addWidget(self.note)
        self.cancel.setEnabled(False)
        self.csv.setEnabled(False)

    def selection(self):
        i=self.table.currentRow()
        if 0<=i<len(self.rows):
            row=self.rows[i]
            self.note.setText(row["error"] or f"Прочитано кадров  {row['frames']}    /    "
                              f"Измерений  {row['samples']}    /    Надёжных поз  {row['known']}")

    def choose(self):
        directory=QFileDialog.getExistingDirectory(self,"Папка видеозаписей")
        if directory:
            self.analyze(directory)

    def analyze(self,directory):
        from batch import analyze_folder
        self.folder=Path(directory)
        self.stop=threading.Event()
        self.rows=[]
        self.table.setRowCount(0)
        self.cancel.setEnabled(True)
        self.open.setEnabled(False)
        self.csv.setEnabled(False)
        self.info.setText("Чтение файлов…")
        self.note.setText("Ожидание первого результата…")
        def notify(row):
            self.app.jobs.done.emit(self.add,row)
        self.app.jobs.work(lambda:analyze_folder(directory,stop=self.stop,on_row=notify),
                           self.finish,lambda text:self.finish([],text))

    def abort(self):
        if self.stop:
            self.stop.set()

    def add(self,r):
        from batch import describe
        self.rows.append(r)
        put(self.table,len(self.rows)-1,[r["filename"],timecode(r["duration_ms"]),describe(r),
                                     timecode(r["first_ms"]),r["incidents"],
                                     dec(100*r["pose_ratio"]) if r["samples"] else "—", dec(r["seconds"],2)])
        self.info.setText(f"Обработано  {len(self.rows)}")
        if len(self.rows)==1:
            self.table.selectRow(0)

    def finish(self,rows,error=""):
        self.open.setEnabled(True)
        self.cancel.setEnabled(False)
        self.csv.setEnabled(bool(self.rows))
        msg="Остановлено" if self.stop.is_set() else "Завершено"
        self.info.setText(f"{msg}    /    Файлов {len(self.rows)}")
        if error or not self.rows:
            self.note.setText(error or "В этой папке нет обработанных видео.")

    def export(self):
        from batch import export_csv
        path=QFileDialog.getSaveFileName(self,"Сохранить сводку","Анализ папки.csv","Таблица (*.csv)")[0]
        if path:
            values=list(self.rows)
            self.app.jobs.work(lambda:export_csv(path,values),
                              lambda n:self.app.notice(f"В таблице сохранено строк • {n}"))
