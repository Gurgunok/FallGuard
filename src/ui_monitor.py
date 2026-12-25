"""Главный экран FallGuard: визуализация, временная шкала и отдельные статусы."""

from collections import deque
from datetime import datetime
import math

from PySide6.QtCore import Qt, QPointF, QRectF, QTimer, QSize
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication,QDialog,QFrame,QMenu,QPlainTextEdit,
                               QSizePolicy,QToolTip,QWidget)

from design import (BLUE, CENTER, CYAN, FADE_MS, GOLD, GRAY, GREEN, LEFT, MODES,
                    MUTED, NIGHT, ORANGE, PANEL, PHASE, RED, RIGHT, SKY, VOID, WHITE,
                    Button, Combo, INK, alpha, animate, block, brackets, cross, dec,
                    draw_text, font, glyph, label, layout, lerp, poly, timecode)
from journal import EVENTS, MARKS, ORIGINS


DESCRIPTIONS = {
    "normal": "Обычная активность", "low": "Низкое положение",
    "prolonged": "Длительная низкая поза", "warning": "Требуется внимание",
    "fall": "Возможное падение", "inactive": "Нет движения после падения",
    "recovery": "Возможное восстановление", "outside": "Человек вне поля зрения",
    "unknown": "Недостаточно данных",
}
COLORS = {"alert": RED, "inactive": ORANGE, "recovered": SKY, "low": GOLD}
LOW_NOTICE="Длительная низкая поза. Проверьте состояние человека"


def low_only(row):
    return bool(row and row.get("kind")=="low")


def duration_text(ms):
    return "—" if ms is None else dec(ms/1000,1)+" с"


def low_progress(item):
    """Длительность приходит из детектора и не зависит от скорости воспроизведения."""
    elapsed=getattr(item,"low_ms",None)
    if elapsed is None:
        elapsed=getattr(item,"features",{}).get("low_ms")
    if elapsed is None:
        return ""
    threshold=getattr(item,"low_threshold_ms",None) or 30000
    title="Демо" if getattr(item,"low_demo",False) else "Порог"
    return f"{duration_text(elapsed)}   /   {title} {threshold//1000} с"


def elapsed(row,session,now=None):
    """События открытого сеанса привязаны к шкале источника. Прочие — к дате регистрации."""
    if session and row["run_id"]==session.run_id:
        delta=session.current_ms-row["first_ms"]
        if delta<0:
            return "дальше по записи"
        seconds=int(delta//1000)
    else:
        try:
            when=datetime.fromisoformat(row["created"]).astimezone()
            seconds=max(0,int(((now or datetime.now().astimezone())-when).total_seconds()))
        except (ValueError,TypeError):
            return "давность неизвестна"
    if seconds==0:
        return "только что"
    d,rest=divmod(seconds,86400)
    h,rest=divmod(rest,3600)
    m,s=divmod(rest,60)
    if d:
        return f"{d} д {h} ч назад"
    if h:
        return f"{h} ч {m} мин назад"
    return (f"{m} мин " if m else "")+f"{s} с назад"


class PendingBanner(QWidget):
    """Неразобранные события видны и при переключении источника либо раздела."""
    def __init__(self,app):
        super().__init__()
        self.app=app
        self.rows=[]
        self.row=None
        self.setFixedHeight(64)
        self.why=Button("Почему сработало?",self.explain,"info","alert",height=34)
        self.jump=Button("К записи",self.show_details,"right","light",height=34)
        self.why.setParent(self)
        self.jump.setParent(self)
        self.time=QTimer(self)
        self.time.timeout.connect(self.update)
        self.hide()

    def bind(self,rows,session):
        pending=[r for r in rows if not r["mark"]]
        run=session.run_id if session else None
        self.rows=pending
        # У активной тревоги падения приоритет над предупреждением о положении.
        self.row=min(pending,key=lambda r:(low_only(r),r["run_id"]!=run,r["origin"]!="camera"),default=None)
        self.why.kind="light" if low_only(self.row) else "alert"
        self.why.update()
        self.setVisible(bool(self.row))
        if self.row:
            r=self.row
            self.setToolTip(f"{r['source']}  •  Сеанс № {r['run_id']}  •  Сигнал № {r['id']}  •  "
                            f"{timecode(r['first_ms'])}  •  {EVENTS[r['state']]}")
            if not self.time.isActive():
                self.time.start(1000)
        else:
            self.time.stop()
        self.update()

    def show_details(self):
        if self.row:
            self.app.history(self.row["id"])

    def explain(self):
        if self.row:
            self.app.explain(self.row["id"])

    def resizeEvent(self,e):
        w=self.width()
        self.jump.setText("К записи" if w>=990 else "")
        self.jump.setToolTip("К записи происшествия")
        self.jump.setGeometry(w-(117 if w>=990 else 48),15,101 if w>=990 else 36,34)
        self.why.setGeometry(self.jump.x()-188,15,178,34)

    def paintEvent(self,e):
        if not self.row:
            return
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        r=self.row
        low=low_only(r)
        fg=NIGHT if low else WHITE
        p.fillRect(self.rect(),QColor(GOLD if low else "#9C2228"))
        p.setBrush(alpha(WHITE,13))
        p.setPen(Qt.NoPen)
        p.drawPolygon(poly(0,0,w*.5,0,w*.5-48,h,0,h))
        p.fillRect(0,h-2,w,2,QColor("#AE7100" if low else RED))
        glyph(p,"warning",13,18,26,fg)
        wide=self.width()>=940
        width=self.why.x()-60
        title=LOW_NOTICE if low else f"Возможное падение  № {r['id']}   ·   Требуется проверка"
        if len(self.rows)>1:
            title+=f"    +{len(self.rows)-1}"
        title_px=17 if wide else 15
        while title_px>12 and QFontMetrics(font(title_px,"medium")).horizontalAdvance(title)>width:
            title_px-=1
        draw_text(p,QRectF(51,5,width,25),title,title_px,fg,"medium")
        age=elapsed(r,self.app.session)
        first=timecode(r["first_ms"])
        update="  ·  "+EVENTS[r["state"]] if r["state"] not in ("alert","low") else ""
        length=("   /   "+duration_text(r.get("low_ms"))) if low else ""
        if low and r.get("low_demo"):
            length+=" · демо"
        suffix=f"   /   {first}{length}   /   {age}{update}"
        pixels=QFontMetrics(font(13)).horizontalAdvance(suffix)
        name=(f"№ {r['id']}   /   " if low else "")+r["source"]
        src=QFontMetrics(font(13)).elidedText(name,Qt.ElideMiddle,max(40,int(width-pixels-3)))
        draw_text(p,QRectF(51,30,width,25),src+suffix,13,NIGHT if low else "#fff1ef")


class WhyDialog(QDialog):
    def __init__(self,app,key):
        super().__init__(app)
        self.setWindowTitle("FallGuard  /  Почему сработало?")
        self.setMinimumSize(540,335)
        self.resize(min(745,max(540,app.width()-90)),min(596,max(335,app.height()-85)))
        col=layout(self,vertical=True,pad=20,gap=11)
        col.addWidget(label(f"Почему сработало?   /   № {key}",23,INK,"thin"))
        self.body=QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setPlainText("Чтение сведений из локального журнала…")
        self.body.setFont(font(14))
        col.addWidget(self.body,1)
        line=layout()
        col.addLayout(line)
        line.addWidget(label("Только производные значения. Исходных кадров здесь нет.",13,INK,wrap=True),1)
        line.addWidget(Button("Закрыть",self.close,"close","primary"))
        self.resolved=False
        def display(text):
            self.body.setPlainText(text or "Сведения о причине отсутствуют.")
            self.resolved=True
        app.jobs.sql(lambda db:db.why(key),display,display)


def phase_of(item):
    if item is None:
        return "unknown"
    if item.pose is None or not getattr(item,"trusted",True):
        return "outside" if getattr(item,"phase","")=="outside" else "unknown"
    if item.event=="low":
        return "prolonged"
    if item.event=="recovered":
        return "recovery"
    if getattr(item,"phase",None)=="normal" and getattr(item,"risk_pending",False):
        return "warning"
    if hasattr(item, "phase") and item.phase in PHASE:
        return item.phase
    if item.pose is None:
        return "unknown"
    if item.event in ("alert","inactive","recovered"):
        return dict(alert="fall",inactive="inactive",recovered="recovery")[item.event]
    return {"Низкая поза": "low", "Нет движения": "inactive", "Инцидент открыт": "fall"}.get(item.state,"normal")


def observation(item,record):
    """В журнале хранится история, на экране — только состояние текущего наблюдения."""
    phase=phase_of(item)
    if item is None:
        return phase,"Ожидание источника"
    if phase in ("outside","unknown"):
        return phase,DESCRIPTIONS[phase]
    same_pending=bool(record and not record["mark"] and item.ms>=record["first_ms"] and
                      (record["state"]!="recovered" or item.ms<record["last_ms"]))
    if phase=="normal" and same_pending and getattr(item,"risk_pending",None) is not False:
        phase="warning"
    if phase=="warning" and (same_pending or getattr(item,"risk_pending",False)):
        return phase,"Сигнал требует проверки" if same_pending else "Состояние требует внимания"
    if phase in ("low","prolonged"):
        return phase,low_progress(item) or DESCRIPTIONS[phase]
    return phase,DESCRIPTIONS[phase]


def set_status(widget, state):
    if getattr(widget,"target",None) == state:
        return
    old = widget.color
    widget.target = state
    def step(v):
        widget.color=lerp(old,state,v)
        widget.update()
    animate(widget,step)


def fitted(bounds, sw, sh):
    factor = min(bounds.width()/sw, bounds.height()/sh)
    w,h = sw*factor,sh*factor
    return QRectF(bounds.center().x()-w/2,bounds.center().y()-h/2,w,h)


def image_for(item, mode):
    if item is None:
        return None
    if mode == "original":
        return item.original
    if mode == "overlay":
        return item.frame
    return getattr(item, "skeleton", None)


class Video(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setMinimumSize(250,110)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.pad = 7
        self.error = ""
        self.info = ""
        self.mode = "privacy"
        self.array = self.img = self.item = None
        self.color = QColor(CYAN)
        self.border = None
        self.fitted = QRectF()
        self.buttons = QWidget(self)
        self.buttons.setAttribute(Qt.WA_TranslucentBackground)
        b = layout(self.buttons, gap=10)
        b.addWidget(Button("Открыть файл", app.choose, "file", "cyan", height=43))
        b.addWidget(Button("Веб-камера", lambda:app.go(4), "camera", "dark", height=43))
        self.buttons.adjustSize()

    def resizeEvent(self, e):
        self.buttons.move((self.width()-self.buttons.width())//2,
                          min(self.height()-53,self.height()//2+37))
        super().resizeEvent(e)

    def set_item(self, item=None, mode=None, info="", error=""):
        self.item, self.info, self.error = item, info, error
        if mode:
            self.mode=mode
        self.buttons.setVisible(item is None and not info)
        data = self.array = image_for(item, self.mode)
        if data is None:
            self.img = None
        else:
            if not data.flags.c_contiguous:
                self.array = data = data.copy()
            self.img=QImage(data.data,data.shape[1],data.shape[0],data.strides[0],QImage.Format_BGR888)
        set_status(self, PHASE[phase_of(item)] if item else (ORANGE if error else CYAN))
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.app.fullscreen()

    def guidance(self,p):
        """Выноска привязана к границе области измеренных точек и не перекрывает её."""
        item=self.item
        phase=phase_of(item)
        w,h=self.width(),self.height()
        if item.pose is None or not getattr(item,"trusted",True):
            title=("Кадр между измерениями" if getattr(item,"measured",True) is False else
                   "Отслеживание потеряно" if getattr(item,"posture","")=="Отслеживание потеряно" else
                   "Человек не виден" if phase=="outside" else "Недостаточно данных")
            draw_text(p,QRectF(10,h/2-16,w-20,32),title,21,MUTED,"thin",CENTER)
            return
        from skeleton import KEYS
        f=self.fitted
        sw,sh=self.img.width(),self.img.height()
        seen=[(f.x()+f.width()*x/sw,f.y()+f.height()*y/sh) for k,(x,y,q) in item.points.items()
              if q>=.40 and 0<=x<sw and 0<=y<sh and (k==0 or k in KEYS)]
        if len(seen)<4:
            return
        x,y=zip(*seen)
        a,b=min(x),min(y)
        right,bottom=max(x),max(y)
        record=self.app.monitor.record
        first=record["first_ms"] if record and record["run_id"]==self.app.session.run_id else None
        title="ОРИЕНТИРЫ"
        detail=f"Отображено точек   {len(seen)}"
        if phase=="fall":
            title="ВОЗМОЖНОЕ ПАДЕНИЕ"
            detail="Сигнал    "+timecode(item.ms)
        elif phase=="inactive":
            title="НЕТ ДВИЖЕНИЯ"
            detail=("Сигнал    "+timecode(first)) if first is not None else timecode(item.ms)
        elif phase in ("low","prolonged"):
            title="НИЗКАЯ ПОЗА"
            detail=low_progress(item) or timecode(item.ms)
        elif phase=="recovery":
            title="ПОДЪЁМ КОРПУСА"
            detail="Момент    "+timecode(item.ms)
        elif phase=="warning":
            title="ВНИМАНИЕ"
            detail="Проверьте сигнал" if getattr(item,"risk_pending",False) else "Проверьте движение"
        left=a>=w-right
        bw,bh=188,58
        left_x=28 if left else w-bw-28
        top=34 if b>bh+72 or max(a,w-right)>bw+72 else h-bh-34
        box=QRectF(left_x,top,bw,bh)
        area=QRectF(a-24,b-24,right-a+48,bottom-b+48)
        if area.intersects(box) or w<400 or h<200:
            return
        end_x=a-17 if left else right+17
        end_y=b-16 if top<h/2 else bottom+15
        start_x=box.right() if left else box.left()
        start_y=box.center().y()
        elbow=end_x-(18 if left else -18)
        if b>box.bottom() or bottom<box.top():
            end_y=b-25 if top<h/2 else bottom+25
        c=self.color
        p.setPen(QPen(alpha(c,127),1))
        p.drawPolyline(poly(start_x,start_y,elbow,start_y,end_x,end_y))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(c))
        p.drawPolygon(poly(end_x-3,end_y,end_x,end_y-3,end_x+3,end_y,end_x,end_y+3))
        p.fillRect(box,alpha(PANEL,220))
        p.fillRect(QRectF(left_x,top,2,bh),c)
        p.setBrush(alpha(c,20))
        p.drawPolygon(poly(left_x,top,box.right(),top,box.right()-14,top+27,left_x,top+27))
        draw_text(p,box.adjusted(11,2,-2,-31),title,12,c,"medium",tracking=.7)
        draw_text(p,box.adjusted(11,26,-2,-3),detail,14,WHITE)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(3,3,-3,-3)
        w,h = self.width(),self.height()
        p.fillRect(self.rect(),QColor(VOID))
        c = self.border or self.color
        if self.img is not None:
            self.fitted=fitted(r.adjusted(4,4,-4,-4), self.img.width(), self.img.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(self.fitted,self.img)
            if self.mode=="privacy":
                # Тонкие координатные отметки только в приватном режиме.
                for x in range(w//2%100,w,100):
                    for y in range(h//2%100,h,100):
                        cross(p,x,y,"#1b384a",2)
                self.guidance(p)
        else:
            # Статическая сетка видна только без изображения.
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(alpha("#5589a9",16),1))
            for x in range(w//2%55,w,55):
                p.drawLine(x,0,x,h)
            for y in range(h//2%55,h,55):
                p.drawLine(0,y,w,y)
            p.setPen(Qt.NoPen)
            for x,y in [(38,36),(38,h-36),(w-38,36),(w-38,h-36)]:
                cross(p,x,y,"#214259",5)
            p.setPen(Qt.NoPen)
            p.setBrush(alpha(BLUE,8))
            p.drawPolygon(poly(0,0,w*.35,0,0,h*.82))
            p.drawPolygon(poly(w*.59,h,w,h*.13,w,h))
            center=h/2
            if h>=270:
                size=58
                top=center-112
                p.setPen(QPen(alpha(c,100),1))
                p.setBrush(alpha(c,12))
                p.drawPolygon(poly(w/2,top,w/2+size/2,top+size/2,w/2,top+size,w/2-size/2,top+size/2))
                glyph(p,"warning" if self.error else "monitor",w/2-14,top+15,28,c)
                for x in (w/2-77,w/2+42):
                    p.fillRect(QRectF(x,top+29,35,1),alpha(c,100))
            heading = ("Источник недоступен" if self.error else self.info or "Выберите источник")
            draw_text(p,QRectF(8,center-49,w-16,42),heading,28 if w>560 else 24,
                      WHITE,"thin",CENTER)
            if self.error:
                p.setPen(QColor("#ffa774"))
                p.setFont(font(13))
                p.drawText(QRectF(18,center-8,w-36,42), Qt.AlignHCenter|Qt.AlignTop|Qt.TextWordWrap,self.error)
            elif not self.info:
                draw_text(p,QRectF(12,center-4,w-24,24),"Для начала наблюдения откройте файл или выберите камеру",
                          13,MUTED,"normal",CENTER)
        if self.mode != "original" or self.img is None:
            # Рамка вне области изображения. В «Без наложений» скрыта полностью.
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(alpha(c,140 if self.border else 70),1.6 if self.border else 1))
            p.drawRect(r)
            brackets(p,r,c,23,2.4 if self.border else 1.6)
            for x in (w//2-1,w//2+1):
                p.fillRect(x,1,1,7,alpha(c,160))
                p.fillRect(x,h-8,1,7,alpha(c,160))
            for x in (1,w-7):
                for i in range(-2,3):
                    p.fillRect(x,h//2+i*11,6 if not i else 3,1,alpha(c,130))


class Timeline(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app=app
        self.ms=self.total=0
        self.markers=[]
        self.low_times=set()
        self.pins=[]
        self.preview=None
        self.setMouseTracking(True)
        self.setFixedHeight(39)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Временная шкала. Стрелки перемещают на пять секунд.")

    def update_time(self, ms=0, total=0):
        self.ms,self.total=ms,total or 0
        self.setCursor(Qt.PointingHandCursor if self.total else Qt.ArrowCursor)
        self.update()

    def bar(self):
        return 88,self.width()-88

    def x(self, ms):
        l,r=self.bar()
        return l+(r-l)*min(1,max(0,ms/max(1,self.total)))

    def locate(self, point):
        l,r=self.bar()
        ms=int(max(0,min(1,(point.x()-l)/max(1,r-l)))*self.total)
        for t in self.markers:
            if abs(point.x()-self.x(t))<7:
                return t
        return ms

    def mouseMoveEvent(self,e):
        if self.total:
            self.preview=self.locate(e.position())
            marker = ("Низкая поза · " if self.preview in self.low_times else
                      "Тревога · " if self.preview in self.markers else "")
            QToolTip.showText(e.globalPosition().toPoint(),marker+timecode(self.preview),self)
            self.update()

    def leaveEvent(self,e):
        self.preview=None
        self.update()

    def mouseReleaseEvent(self,e):
        if self.total and e.button()==Qt.LeftButton:
            self.app.seek(self.locate(e.position()))
            self.preview=None

    def paintEvent(self,e):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        l,r=self.bar()
        y=h/2
        draw_text(p,QRectF(0,0,86,h),timecode(self.ms),13,WHITE,"mono")
        draw_text(p,QRectF(w-86,0,86,h),timecode(self.total) if self.total else "—",13,MUTED,"mono",RIGHT)
        p.fillRect(QRectF(l,y-1,r-l,2),QColor("#385771"))
        p.fillRect(QRectF(l,y-1,self.x(self.ms)-l,2),QColor(CYAN))
        p.setPen(Qt.NoPen)
        for i in range(41):
            x=l+(r-l)*i/40
            p.fillRect(QRectF(x,y+5,1,5 if i%5==0 else 2),QColor("#365266"))
        for t in self.markers:
            x=self.x(t)
            p.setBrush(QColor(GOLD if t in self.low_times else RED))
            p.drawPolygon(poly(x-5,y-12,x+5,y-12,x,y-4))
        for t in self.pins:
            x=self.x(t)
            p.setBrush(QColor(GOLD))
            p.drawPolygon(poly(x-4,y+11,x+4,y+11,x,y+4))
        if self.preview is not None:
            p.fillRect(QRectF(self.x(self.preview),y-7,1,14),QColor(WHITE))
        p.setBrush(QColor(CYAN))
        p.setPen(QPen(QColor(VOID),1))
        p.drawEllipse(QPointF(self.x(self.ms),y),5,5)
        if self.hasFocus():
            brackets(p,QRectF(self.rect()).adjusted(1,1,-1,-1),CYAN,4)


class StatsOverlay(QWidget):
    """Фактические последние значения и временные кривые без догадки о пропущенных кадрах."""
    FIELDS=(("Наклон торса","angle", "°",0,120),("Спуск таза","drop"," L",-.5,1.5),
            ("Скорость","speed"," L/с",-1,3),("Качество точек","quality","",0,1))

    def __init__(self):
        super().__init__()
        self.values=deque(maxlen=400)
        self.setMinimumHeight(110)
        self.setToolTip("L — длина торса. Качество точек не является вероятностью падения.")

    def push(self, item):
        if item is None or self.values and item.ms<=self.values[-1][0]:
            self.values.clear()
        if item is not None:
            self.values.append((item.ms,[getattr(item,k,None) if item.pose is not None else None
                                         for _,k,*_ in self.FIELDS]))
            while self.values and item.ms-self.values[0][0]>5000:
                self.values.popleft()
        self.update()

    def paintEvent(self,e):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        if self.values:
            end,vals=self.values[-1]
        else:
            end,vals=0,[None]*4
        step=(h-24)/4
        for n,(name,field,suffix,low,high) in enumerate(self.FIELDS):
            y=n*step
            value="—" if vals[n] is None else dec(vals[n],1 if n==0 else 2)+suffix
            draw_text(p,QRectF(0,y,w-96,21),name,13,MUTED)
            draw_text(p,QRectF(w-99,y,99,21),value,14,CYAN,"mono",RIGHT)
            if step<30:
                continue
            z=y+step-5
            height=step-30
            for j in range(6):
                p.fillRect(QRectF((w-2)*j/5,y+22,1,height+4),alpha(CYAN,37))
            p.fillRect(QRectF(0,z,w,1),alpha(CYAN,44))
            path=QPainterPath()
            prev=None
            for t,values in self.values:
                if values[n] is None:
                    prev=None
                    continue
                x=(w-2)*(1-(end-t)/5000)
                v=z-height*max(0,min(1,(values[n]-low)/(high-low)))
                if prev is None or t-prev>260:
                    path.moveTo(x,v)
                else:
                    prior=path.currentPosition()
                    center=(prior.x()+x)/2
                    path.cubicTo(center,prior.y(),center,v,x,v)
                prev=t
            p.setPen(QPen(QColor(CYAN),1.7))
            p.drawPath(path)
        draw_text(p,QRectF(0,h-22,w,20),"5 с    /    L — длина торса",12,MUTED)


class Signals(QWidget):
    """Положение тела, состояние инцидента и транспорт всегда подписаны отдельно."""
    def __init__(self, app):
        super().__init__()
        self.app=app
        self.color=QColor(GRAY)
        self.phase="unknown"
        self.posture="Нет наблюдения"
        self.current_item=None
        self.caption="Ожидание источника"
        self.service="Имитация"
        self.record=None
        self.run=None
        self.session_counts=(0,0)
        self.recent_counts=(0,0)
        self.recent=[]
        self.hits=[]
        self.availability=self.quality=None
        self.ack=Button("Принять",self.confirm,"check","cyan",height=33)
        self.ack.setParent(self)
        self.reject=Button("Ложная",self.false_alarm,"close","dark",hint="Отметить ложную тревогу",height=33)
        self.reject.setParent(self)
        self.details=Button("История",self.history,"events","dark",height=33)
        self.details.setParent(self)
        self.telemetry=Button("Показатели",self.switch,"diag","dark",height=30)
        self.telemetry.setParent(self)
        self.help=Button("",self.meaning,"info","dark",hint="Как читать показатели позы",height=25)
        self.help.setParent(self)
        self.stats=StatsOverlay()
        self.stats.setParent(self)
        self.stats.hide()
        self.inspect=False
        self.bind([],None,False)

    def bind(self,rows,run,live):
        self.run=run
        self.recent=[r for r in rows if r["run_id"]==run][:3]
        self.record=next(iter(self.recent),None)
        self.update_status()
        r=self.record
        self.ack.setVisible(bool(r and not r["mark"]))
        self.reject.setVisible(bool(r and not r["mark"]))
        self.details.setVisible(bool(r))
        self.reflow()
        self.update()
        return r

    def current(self,packet):
        self.stats.push(packet.item if packet else None)
        self.current_item=packet.item if packet else None
        if packet:
            item=packet.item
            self.posture=getattr(item,"posture",None) or ("Поза отслеживается" if item.pose else "Нет данных")
            if not getattr(item,"trusted",True) and self.posture!="Отслеживание потеряно":
                self.posture="Недостаточно данных"
            self.availability=packet.known/packet.n if packet.n else None
            self.session_counts=packet.known,packet.n
            self.recent_counts=getattr(packet,"recent_known",0),getattr(packet,"recent_n",0)
            self.quality=getattr(item,"quality",None) if item.pose is not None and getattr(item,"trusted",True) else None
        else:
            self.phase="unknown"
            self.posture="Нет наблюдения"
            self.session_counts=self.recent_counts=(0,0)
            self.quality=self.availability=None
        self.update_status()

    def update_status(self):
        self.phase,self.caption=observation(self.current_item,self.record)
        set_status(self,PHASE[self.phase])
        self.update()

    def meaning(self):
        dlg=QDialog(self)
        dlg.setWindowTitle("Показатели наблюдения")
        dlg.resize(515,360)
        box=layout(dlg,vertical=True,pad=22,gap=9)
        for heading,text in (
            ("Качество точек сейчас","Оценка надёжности опорных ориентиров текущего кадра, от 0 до 1. "
             "Она не показывает вероятность падения."),
            ("Доля кадров с позой за сеанс","Число успешных измерений, делённое на число выполненных анализов. "
             "Отсутствие человека и потеря ориентиров уменьшают долю. Ожидание запуска и пропущенные кадры не считаются."),
            ("За последние 5 секунд","Та же доля на недавнем участке источника. Высокое качество сейчас "
             "возможно при низкой доле за сеанс, если человек недавно вернулся в кадр.")):
            box.addWidget(label(heading,16,INK,"medium"))
            box.addWidget(label(text,14,INK,wrap=True))
        box.addWidget(Button("Понятно",dlg.accept,"check","primary"))
        dlg.exec()
        dlg.deleteLater()

    def confirm(self):
        if self.record:
            self.app.mark(self.record["id"],"ack")

    def false_alarm(self):
        if self.record:
            self.app.mark(self.record["id"],"false")

    def history(self):
        if self.record:
            self.app.history(self.record["id"])

    def switch(self):
        if self.height()-self.end_metrics<150:
            dialog=QDialog(self)
            dialog.setWindowTitle("Динамика движения")
            dialog.resize(380,330)
            dialog.setStyleSheet("QDialog {background:"+PANEL+"}")
            body=layout(dialog,vertical=True,pad=14)
            plot=StatsOverlay()
            plot.values=self.stats.values
            body.addWidget(plot,1)
            body.addWidget(Button("Закрыть",dialog.accept,"close","dark"))
            timer=QTimer(dialog)
            timer.timeout.connect(plot.update)
            timer.start(140)
            dialog.exec()
            dialog.deleteLater()
            return
        self.inspect=not self.inspect
        self.telemetry.setText("События" if self.inspect else "Показатели")
        self.telemetry.set_symbol("events" if self.inspect else "diag")
        self.reflow()
        self.update()

    def reflow(self):
        w,h=self.width(),self.height()
        self.tight=h<550
        self.margin=12 if self.tight else 18
        m=self.margin
        self.top=80 if self.tight else 99
        self.end=self.top+(119 if self.tight else 137) if self.record else self.top+69
        self.notice=self.end+8
        self.end_metrics=self.notice+(132 if self.tight else 150)
        self.help.setGeometry(w-m-27,self.notice+(48 if self.tight else 57),26,25)
        if self.record:
            n=(w-2*m-42)//2
            self.ack.setGeometry(m,self.end-38,n,33)
            self.reject.setGeometry(m+n+4,self.end-38,n,33)
            self.details.setText("")
            self.details.setToolTip("История происшествия")
            self.details.setGeometry(m+n*2+8,self.end-38,34,33)
            if self.record["mark"]:
                self.details.setText("История")
                self.details.setGeometry(m,self.end-38,w-2*m,33)
        t=self.end_metrics+5
        self.telemetry.setGeometry(w-m-125,t,125,30)
        self.stats.setGeometry(m,t+33,w-2*m,max(50,h-t-38))
        self.stats.setMinimumHeight(40)
        self.stats.setVisible(self.inspect and h-t>=142)
        self.telemetry.setVisible(h>=t+34)

    def resizeEvent(self,e):
        self.reflow()

    def mousePressEvent(self,e):
        for rect,key in self.hits:
            if rect.contains(e.position()):
                self.app.history(key)
                break

    def paintEvent(self, e):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        m=self.margin
        body=w-2*m
        p.fillRect(self.rect(),QColor(PANEL))
        p.setPen(Qt.NoPen)
        p.setBrush(alpha(CYAN,7))
        p.drawPolygon(poly(w-105,0,w,0,w,172))
        p.fillRect(0,0,w,2,self.color)
        draw_text(p,QRectF(m,9,body,18),"СЕЙЧАС  /  ПОЛОЖЕНИЕ ТЕЛА",11,MUTED,"medium",tracking=1.1)
        f=23 if body>250 else 20
        while QFontMetrics(font(f,"thin")).horizontalAdvance(self.posture)>body-2 and f>15:
            f-=1
        draw_text(p,QRectF(m,25,body,31),self.posture,f,WHITE,"thin")
        symbol = "warning" if self.phase in ("low","prolonged","warning","fall","inactive") else (
            "info" if self.phase in ("unknown","outside") else "check")
        glyph(p,symbol,m,self.top-24,16,self.color)
        status_text=self.caption
        if self.posture=="Отслеживание потеряно":
            status_text="Нет надёжной позы"
        draw_text(p,QRectF(m+22,self.top-27,body-20,21),status_text,13,self.color,"medium")

        row=self.record
        y=self.top
        if row:
            key=row["id"]
            waiting=not row["mark"]
            low=low_only(row)
            c=(GOLD if low else RED) if waiting else COLORS[row["state"]]
            header=("НИЗКАЯ ПОЗА" if low else "СИГНАЛ")+f"  № {key}"
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#885006" if low else "#AA302F") if waiting else alpha(c,26))
            p.drawPolygon(poly(0,y,w-18,y,w,y+18,w,y+30,0,y+30))
            draw_text(p,QRectF(m,y,body-78,30),header,12,WHITE if waiting else c,"medium",tracking=.5)
            draw_text(p,QRectF(w-m-86,y,86,30),timecode(row["first_ms"]),13,WHITE,"mono",RIGHT)
            text=MARKS.get(row["mark"],"Ожидает решения")
            draw_text(p,QRectF(m,y+32,body,23),text,16,WHITE,"medium")
            tag=EVENTS[row["state"]]
            label_width = QFontMetrics(font(12,"medium")).horizontalAdvance(tag)+10
            draw_text(p,QRectF(m,y+53,label_width,20),tag,12,COLORS[row["state"]],"medium")
            draw_text(p,QRectF(m+label_width,y+53,body-label_width,20),row["source"],12,MUTED,"normal",RIGHT)
        else:
            p.fillRect(m,y+2,body,1,alpha(MUTED,50))
            draw_text(p,QRectF(m,y+10,body,18),"ТЕКУЩИЙ СЕАНС",11,MUTED,"medium",tracking=1.3)
            draw_text(p,QRectF(m,y+29,body,27),"Нет активного сигнала",17,WHITE)
        y=self.notice
        p.fillRect(m,y,body,1,alpha(MUTED,46))
        draw_text(p,QRectF(m,y+8,body,17),"ДОСТАВКА ТЕКСТА" if row else "РЕЖИМ УВЕДОМЛЕНИЙ",11,MUTED,"medium",tracking=1.2)
        info=row["delivery"] if row else self.service
        glyph(p,"send",m,y+29,16,CYAN)
        draw_text(p,QRectF(m+23,y+24,body-23,26),info,15,WHITE)
        y+=48 if self.tight else 57
        p.fillRect(m,y,body,1,alpha(MUTED,46))
        draw_text(p,QRectF(m,y+4,body-80,20),"Качество точек сейчас",13,MUTED)
        draw_text(p,QRectF(w-m-88,y+4,55,20),dec(self.quality,2),15,WHITE,"mono",RIGHT)
        for i,(caption,counts) in enumerate((("Поза за 5 с",self.recent_counts),("Поза за сеанс",self.session_counts))):
            known,total=counts
            value=f"{known}/{total}   {dec(100*known/total)} %" if total else "—"
            yy=y+5+(1+i)*(22 if self.tight else 26)
            draw_text(p,QRectF(m,yy,96,20),caption,13,MUTED)
            draw_text(p,QRectF(m+90,yy,body-90,20),value,13,WHITE,"mono",RIGHT)
        y=self.end_metrics
        p.fillRect(m,y,body,1,alpha(MUTED,46))
        draw_text(p,QRectF(m,y+6,body-126,29),"ДИНАМИКА" if self.inspect else "СОБЫТИЯ",
                  11,MUTED,"medium",tracking=1.)
        self.hits=[]
        if not self.stats.isVisible():
            y+=42
            if not self.recent:
                draw_text(p,QRectF(m,y,body,21),"Событий пока нет",14,MUTED)
            for i,r in enumerate(self.recent):
                if y+38>h:
                    break
                c=COLORS[r["state"]]
                self.hits.append((QRectF(m,y,body,38),r["id"]))
                p.fillRect(m+4,y,1,43,alpha(MUTED,70))
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(c))
                p.drawPolygon(poly(m,y+10,m+4,y+6,m+8,y+10,m+4,y+14))
                text=f"№ {r['id']}  ·  {r['source']}"
                draw_text(p,QRectF(m+17,y,body-95,20),text,13,WHITE,"medium")
                draw_text(p,QRectF(w-m-78,y,78,20),timecode(r["first_ms"]),13,MUTED,"mono",RIGHT)
                draw_text(p,QRectF(m+17,y+18,body-17,19),MARKS.get(r["mark"],"Без решения"),12,c)
                y+=44


class Monitor(QWidget):
    def __init__(self,app):
        super().__init__()
        self.app=app
        self.packet=None
        self.session=None
        self.mode="privacy"
        self.name="Источник не выбран"
        self.message=""
        self.rows=[]
        self.record=None
        self.active=False
        self.stale=False
        self.state_text="Ожидание"
        self.spectral=QColor(CYAN)
        self.main=layout(self,vertical=True,pad=(16,10,16,14),gap=8)
        self.head=layout(gap=7)
        self.main.addLayout(self.head)
        self.heading=label("МОНИТОРИНГ",18,WHITE,"display",1.3)
        self.head.addWidget(self.heading)
        self.head.addStretch()
        self.file=Button("Файл",app.choose,"file","dark",hint="Открыть файл  ·  Ctrl+O")
        self.camera=Button("Камера",lambda:app.go(4),"camera","dark")
        self.stop=Button("Остановить",app.stop_camera,"stop","danger",hint="Остановить веб-камеру")
        self.export=Button("Экспорт",app.export,"download","dark")
        self.full=Button("",app.fullscreen,"fullscreen","dark",hint="Полный экран  ·  F11")
        self.clock=label("",15,MUTED,"mono")
        self.clock.setMinimumWidth(76)
        for widget in (self.file,self.camera,self.stop,self.export,self.full,self.clock):
            self.head.addWidget(widget)
        self.stop.hide()
        self.clock_timer=QTimer(self)
        self.clock_timer.timeout.connect(self.tick)
        self.clock_timer.start(1000)
        self.tick()
        lower=layout(gap=14)
        self.main.addLayout(lower,1)
        self.col=layout(vertical=True,gap=5)
        lower.addLayout(self.col,1)
        self.signals=Signals(app)
        lower.addWidget(self.signals)
        self.source=label("",14,WHITE,"medium")
        self.source.setMinimumWidth(25)
        self.source.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        status=layout(gap=5)
        status.addWidget(self.source,1)
        self.conn=label("",13,MUTED,"normal")
        status.addWidget(self.conn)
        self.col.addLayout(status)
        self.video=Video(app)
        self.col.addWidget(self.video,1)
        info=layout(gap=8)
        self.info=label("",13,MUTED)
        self.info.setMinimumWidth(45)
        self.info.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        info.addWidget(self.info,1)
        self.rate=label("",14,CYAN,"mono")
        info.addWidget(self.rate)
        self.col.addLayout(info)
        self.timeline=Timeline(app)
        self.col.addWidget(self.timeline)
        controls=layout(gap=4)
        self.col.addLayout(controls)
        self.commands=[]
        for symbol,hint,fn in [
            ("restart","Сначала  ·  Home",app.restart),
            ("back","Назад на 5 секунд  ·  ←",lambda:app.skip(-5000)),
            ("prev","Предыдущий кадр  ·  Alt+←",lambda:app.step(-1)),
            ("play","Пауза или продолжение  ·  Пробел",app.pause),
            ("next","Следующий кадр  ·  Alt+→",lambda:app.step(1)),
            ("skip","Вперёд на 5 секунд  ·  →",lambda:app.skip(5000)),
            ("mark","К ближайшей тревоге  ·  J",app.jump),
            ("annotate","Поставить метку  ·  M",lambda:app.annotate()),
        ]:
            b=Button("",fn,symbol,"cyan" if symbol=="play" else "control",hint=hint,height=36)
            self.commands.append(b)
            controls.addWidget(b)
        controls.addStretch()
        self.speed=Combo({.25:"0,25×",.5:"0,5×",1.:"1×",1.5:"1,5×",2.:"2×",4.:"4×"},True)
        self.speed.setToolTip("Скорость воспроизведения")
        self.speed.choose(1.)
        self.speed.currentIndexChanged.connect(lambda _: app.speed(self.speed.currentData()))
        controls.addWidget(self.speed)
        self.display=Combo(MODES,True)
        self.display.setToolTip("Режим изображения")
        self.display.currentIndexChanged.connect(lambda _: app.set_mode(self.display.currentData()))
        controls.addWidget(self.display)
        self.set_source(None)

    def tick(self):
        self.clock.setText(datetime.now().strftime("%H:%M:%S"))

    def resizeEvent(self,e):
        w,h=self.width(),self.height()
        tight=w<970
        self.main.setContentsMargins(*(8,5,8,7) if tight else (16,10,16,14))
        self.main.setSpacing(5 if tight else 8)
        self.signals.setFixedWidth(max(265,round(w*(.27 if w>1610 else .30))))
        self.heading.setVisible(w>=680)
        self.clock.setVisible(w>680)
        self.timeline.setFixedHeight(29 if h<560 else 38)
        for b in self.commands:
            b.setFixedSize(*( (30,32) if tight else (36,36) ))
        self.speed.setFixedWidth(74 if tight else 87)
        self.display.setFixedWidth(145 if tight else 165)
        self.relabel()
        super().resizeEvent(e)

    def paintEvent(self,e):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor(NIGHT))

    def relabel(self):
        session=self.session
        prefix=ORIGINS.get(session.origin,"")+"    /    " if session and not session.camera else ""
        if self.source.width()<290:
            prefix=""
        self.source.setText(self.source.fontMetrics().elidedText(prefix+self.name,Qt.ElideMiddle,
                                                                 max(20,self.source.width()-2)))
        self.source.setToolTip(self.name)
        self.conn.setText("●  "+self.state_text)
        live=bool(session and session.camera and self.packet)
        self.conn.setStyleSheet("color:"+(ORANGE if self.stale else GREEN if live else CYAN if self.active else MUTED))

    def controls(self):
        s=self.session
        self.stop.setVisible(bool(s and s.camera and self.active))
        self.export.setEnabled(bool(s and s.file and self.packet))
        self.speed.setEnabled(bool(s and s.file))
        for i,b in enumerate(self.commands):
            enabled=bool(s and s.file and self.packet)
            if i==3:
                enabled=bool(s and not s.camera and self.packet)
            if i==6:
                enabled=enabled and bool(self.timeline.markers)
            if i==7:
                enabled=bool(s and self.packet)
            b.setEnabled(enabled)
        self.commands[3].set_symbol("pause" if s and not s.paused and self.active else "play")
        self.relabel()

    def set_source(self,session):
        self.session=session
        self.stale=False
        self.name=session.name if session else "Источник не выбран"
        self.active=bool(session)
        self.packet=None
        self.signals.current(None)
        self.video.set_item(mode=self.mode,info="Подготовка источника" if session else "")
        self.info.setText("Анализ на этом компьютере")
        self.timeline.markers,self.timeline.pins=[],[]
        self.timeline.low_times.clear()
        self.timeline.update_time()
        self.rate.setText("— кадр/с")
        self.state_text="Подключение" if session else "Ожидание"
        self.rebind()
        self.controls()

    def rebind(self):
        run=self.session.run_id if self.session else None
        self.record=self.signals.bind(self.rows,run,self.active)
        self.video.border=COLORS.get(self.packet.item.event) if self.packet else None
        own=[r for r in self.rows if r["run_id"]==run]
        self.timeline.low_times={r["low_at_ms"] for r in own if r.get("low_at_ms") is not None}
        self.timeline.markers=sorted({r["first_ms"] for r in own}|self.timeline.low_times)
        self.timeline.pins=[a["ms"] for a in self.app.annotations if a["run_id"]==run]
        self.timeline.update()
        self.video.update()
        self.controls()

    def present(self,packet):
        self.packet=packet
        self.stale=False
        item=packet.item
        self.video.set_item(item,self.mode)
        self.signals.current(packet)
        self.video.border=COLORS.get(item.event)
        self.timeline.update_time(item.ms,packet.duration)
        self.rate.setText(dec(packet.fps)+" кадр/с")
        h,w=item.frame.shape[:2]
        self.info.setText(f"{w} × {h}    /    Кадр {packet.index}" +
                          (f" из {packet.total}" if packet.total else ""))
        self.state_text=("Эфир" if self.session.camera else
                         "Пауза" if self.session.paused else "Воспроизведение")
        self.controls()

    def connection(self,state,age):
        labels={"gap":"Задержка видеопотока","disconnected":"Наблюдение прервано",
                "reconnecting":"Повторное подключение","connecting":"Подключение",
                "stopped":"Остановлено","live":"Эфир"}
        if state=="live" and self.packet:
            self.stale=False
            self.state_text=labels[state]
            self.relabel()
            return
        if state not in ("gap","disconnected","reconnecting"):
            return
        caption=labels[state]
        if not self.stale or self.state_text!=caption:
            self.stale=True
            self.packet=None
            self.state_text=caption
            self.video.set_item(info=caption if state=="gap" else "Наблюдение прервано")
            self.video.border=ORANGE
            self.signals.posture="Нет свежего кадра"
            self.signals.current_item=None
            self.signals.caption="Наблюдение приостановлено"
            self.signals.phase="unknown"
            self.signals.quality=None
            self.signals.stats.push(None)
            set_status(self.signals,GRAY)
            self.signals.update()
            self.rate.setText("— кадр/с")
            self.controls()
        since=f"Последний кадр   /   {dec(age)} с назад" if age is not None else "Кадры не получены"
        self.info.setText(since)

    def error(self,text):
        self.state_text="Недоступен"
        self.active=False
        self.packet=None
        self.stale=bool(self.session and self.session.camera)
        if self.stale:
            text="Наблюдение прервано. "+text
        self.video.border=ORANGE if self.stale else None
        self.video.set_item(error=text)
        self.signals.current(None)
        self.info.setText("Проверьте источник и повторите запуск")
        self.rate.setText("— кадр/с")
        self.controls()
