"""FallGuard. Палитра, типографика, векторные знаки и элементы интерфейса Qt."""

from pathlib import Path
from functools import lru_cache
from PySide6.QtCore import Qt, QPointF, QRectF, QSize, QVariantAnimation, QEasingCurve, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPolygonF, QPalette)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
                               QStyledItemDelegate, QStyle, QListView)

BLUE, CYAN, DEEP = "#00A8E8", "#65D9FF", "#14577A"
NIGHT, PANEL, GLASS, VOID = "#0B1725", "#11283A", "#17364B", "#081421"
SNOW, ICE, WHITE, LINE = "#F5F8FB", "#EAF1F6", "#FFFFFF", "#CFDEE7"
INK, TEXT, MUTED, DIM = "#132739", "#213F55", "#B6CDDE", "#3B5368"
GREEN, GOLD, RED, ORANGE, SKY, GRAY = "#00D6A0", "#F5BB32", "#FF5652", "#FF914F", "#50C5FF", "#A1B3C5"
PHASE = dict(normal=GREEN, warning=GOLD, low=GOLD, prolonged=GOLD, fall=RED,
             inactive=ORANGE, recovery=SKY, unknown=GRAY, outside=GRAY)
MARGINS, GAP, BUTTON_H, CUT, EDGE = 24, 12, 38, 9, 1
QUICK_MS, FADE_MS = 170, 190
ALPHA = dict(hair=45, selection=29, tint=15, shadow=9, layer=235)
CENTER = Qt.AlignCenter
LEFT = Qt.AlignVCenter | Qt.AlignLeft
RIGHT = Qt.AlignVCenter | Qt.AlignRight
MODES = {"privacy": "Только скелет", "original": "Видео", "overlay": "Видео и скелет"}


def alpha(color, opacity):
    c = QColor(color)
    c.setAlpha(opacity)
    return c


def lerp(a, b, t):
    l, r = QColor(a).getRgb(), QColor(b).getRgb()
    return QColor(*[round(i+(j-i)*t) for i, j in zip(l, r)])


def font(px=14, weight="normal", tracking=0):
    family = {"light": "Segoe UI Light", "medium": "Segoe UI Semibold",
              "mono": "Consolas", "thin": "Segoe UI Semilight",
              "display": "Bahnschrift SemiLight", "heading": "Bahnschrift"}.get(weight, "Segoe UI")
    f = QFont(family)
    f.setPixelSize(round(px))
    if weight=="normal":
        f.setWeight(QFont.Medium)
    if tracking:
        f.setLetterSpacing(QFont.AbsoluteSpacing, tracking)
    return f


def poly(*xy):
    return QPolygonF([QPointF(x, y) for x, y in zip(xy[::2], xy[1::2])])


def clip(rect, cut=9):
    l,t,r,b = rect.left(),rect.top(),rect.right(),rect.bottom()
    return poly(l,t, r-cut,t, r,t+cut, r,b, l,b, l,t)


def brackets(p, rect, color, size=12, stroke=1.5):
    p.save()
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(color), stroke))
    for x,sx in [(rect.left(), 1), (rect.right(), -1)]:
        for y,sy in [(rect.top(), 1), (rect.bottom(), -1)]:
            p.drawPolyline(poly(x+sx*size, y, x, y, x, y+sy*size))
    p.restore()


# Глифы построены на сетке 24 × 24. Файлы изображений и шрифты значков не нужны.
PATHS = {
    "monitor": "M2 8V4H7 M17 4H22V8 M22 16V20H17 M7 20H2V16 M3 12H8L10 8L14 16L16 12H21",
    "events": "M5 2V7 M5 13V22 M2 10L5 7L8 10L5 13Z M11 6H21 M11 11H18 M11 16H21",
    "chart": "M3 3V21H22 M6 16L11 10L14 13L21 5 M16 5H21V10",
    "people": "M3 21V18Q4 14 10 14T17 18V21 M6 8a4 4 0 1 0 8 0a4 4 0 1 0 -8 0 M17 5Q22 8 17 11 M19 15Q22 16 22 20",
    "camera": "M2 6H13L16 9V18H2Z M16 10L22 7V17L16 14 M6 10H8",
    "bell": "M4 17L6 14V9A6 6 0 0 1 18 9V14L20 17Z M10 20Q12 23 14 20 M12 2V3",
    "settings": "M3 6H7 M11 6H21 M7 4H11V8H7Z M3 12H14 M18 12H21 M14 10H18V14H14Z M3 18H9 M13 18H21 M9 16H13V20H9Z",
    "check": "M4 12L9 17L20 6",
    "diag": "M2 11H8L11 4L14 19L17 11H22 M3 16H7 M17 6H21",
    "clip": "M3 3H17L21 7V21H3Z M9 8L15 12L9 16Z",
    "file": "M2 18V5H9L11 8H21V11 M2 19L6 11H23L19 19Z",
    "folder": "M2 19V5H9L11 8H22V19Z M8 13H16 M12 10V16",
    "fullscreen":"M3 9V3H9 M15 3H21V9 M3 15V21H9 M15 21H21V15",
    "exit":"M9 3V9H3 M15 3V9H21 M3 15H9V21 M21 15H15V21",
    "play":"M7 4L20 12L7 20Z", "pause":"M7 4V20 M16 4V20",
    "restart":"M4 6V12H10 M4 12A8 8 0 1 1 8 19",
    "stop":"M5 5H19V19H5Z",
    "left":"M16 5L8 12L16 19", "right":"M8 5L16 12L8 19",
    "prev":"M5 5V19 M18 5L8 12L18 19Z", "next":"M19 5V19 M6 5L16 12L6 19Z",
    "skip":"M4 6L12 12L4 18Z M12 6L20 12L12 18Z",
    "back":"M20 6L12 12L20 18Z M12 6L4 12L12 18Z",
    "download":"M12 2V15 M6 10L12 16L18 10 M3 16V21H21V16",
    "mark":"M5 22V3H20L16 8L20 13H5",
    "lock":"M5 10H19V21H5Z M8 10V7A4 4 0 0 1 16 7V10 M12 14V17",
    "link":"M8 11L5 14Q1 19 6 21Q8 22 11 19L14 16 M10 8L14 4Q19 0 21 6Q22 8 19 11L16 14 M8 16L16 8",
    "send":"M2 11L22 3L17 21L11 15L8 19L8 14Z M8 14L21 4",
    "annotate":"M3 21L5 15L17 3L21 7L9 19Z M14 6L18 10 M13 21H21",
    "warning":"M2 20L12 3L22 20Z M12 9V14 M12 16V17",
    "info":"M12 6V8 M12 11V17 M3 12A9 9 0 1 0 21 12A9 9 0 1 0 3 12",
    "target":"M2 12H7 M17 12H22 M12 2V7 M12 17V22 M5 12A7 7 0 1 0 19 12A7 7 0 1 0 5 12",
    "close":"M5 5L19 19 M5 19L19 5", "down":"M5 9L12 16L19 9",
    "add":"M4 12H20 M12 4V20", "menu":"M3 6H21 M3 12H17 M3 18H21",
    "clock":"M3 12A9 9 0 1 0 21 12A9 9 0 1 0 3 12 M12 7V12L16 15",
    "hide":"M3 4L21 21 M8 7Q16 3 22 12L19 16 M16 18Q8 21 2 12L5 9",
    "refresh":"M4 11A8 8 0 0 1 18 6L21 9 M21 4V9H16 M20 13A8 8 0 0 1 6 18L3 15 M3 20V15H8",
    "signal":"M4 20V16 M9 20V12 M14 20V8 M19 20V4",
}


@lru_cache(maxsize=208)
def _glyph(name, color):
    data = (f'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
            f'<path fill="none" stroke="{color}" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round" d="{PATHS[name]}"/></svg>')
    return QSvgRenderer(data.encode())


def glyph(p, name, x, y, size, color):
    if name:
        _glyph(name, QColor(color).name()).render(p, QRectF(x, y, size, size))


BRAND=Path(__file__).resolve().parents[1]/'assets/brand'


@lru_cache(maxsize=2)
def symbol(dark):
    path=BRAND/('dark.svg' if dark else 'light.svg')
    if path.is_file():
        mark=QSvgRenderer(str(path))
        if mark.isValid():
            return mark
    # Если локального знака нет, используем собственную буквенную монограмму.
    return None


def wordmark(p, x, y, size, dark=False, compact=False):
    """Фирменная надпись не зависит от наличия дополнительных ресурсов."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(x, y)
    p.scale(size/40, size/40)
    mark=symbol(bool(dark))
    area=QRectF(0,0,40,40)
    if mark is not None:
        mark.render(p,area)
    else:
        p.setPen(QColor("#65D9FF" if dark else "#087DA6"))
        p.setFont(font(24,"heading",-.7))
        p.drawText(area,CENTER,"FG")
    if not compact:
        p.setPen(QColor(WHITE if dark else INK))
        p.setFont(font(21, "heading", .8))
        p.drawText(QRectF(48, 0, 170, 41), LEFT, "FALL")
        p.setFont(font(21, "display", .8))
        p.drawText(QRectF(99, 0, 100, 41), LEFT, "GUARD")
    p.restore()


def layout(widget=None, *, vertical=False, gap=GAP, pad=0):
    box = (QVBoxLayout if vertical else QHBoxLayout)(widget)
    box.setContentsMargins(*(pad if isinstance(pad, tuple) else (pad,)*4))
    box.setSpacing(gap)
    return box


def block(dest, *, vertical=False, gap=GAP, pad=0, stretch=0, bg=None):
    child = QFrame()
    if bg:
        child.setStyleSheet(f"QFrame {{background:{bg}}} QLabel {{background:transparent}}")
    dest.addWidget(child, stretch)
    return layout(child, vertical=vertical, gap=gap, pad=pad)


def label(text="", size=14, color=INK, face="normal", space=0, wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setFont(font(size,face,space))
    w.setStyleSheet(f"color:{color}; background:transparent")
    w.setWordWrap(wrap)
    return w


def rule(color=LINE):
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet("background:"+color)
    return line


def animate(obj, action, duration=QUICK_MS):
    prev = getattr(obj, "_transition", None)
    if prev:
        prev.stop()
        prev.deleteLater()
        obj._transition = None
    if QApplication.instance().property("reducedMotion"):
        action(1.)
        return
    a = obj._transition = QVariantAnimation(obj)
    a.setStartValue(0.)
    a.setEndValue(1.)
    a.setDuration(duration)
    a.setEasingCurve(QEasingCurve.OutCubic)
    a.valueChanged.connect(action)
    a.start()


class Button(QAbstractButton):
    """Клавиатура и доступность QAbstractButton, собственная векторная отрисовка."""
    def __init__(self, text, action=None, icon="", kind="light", *, hint="", height=BUTTON_H):
        super().__init__()
        self.setText(text)
        self.setToolTip(hint)
        self.setAccessibleName(hint or text)
        self.symbol = icon
        self.kind = kind
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFont(font(14, "medium"))
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        if action:
            self.clicked.connect(lambda _: action())
        self.level = 0.

    def sizeHint(self):
        h = self.height()
        w = QFontMetrics(self.font()).horizontalAdvance(self.text())
        return QSize(max(h, w + (46 if self.symbol else 24)) if self.text() else h, h)

    def set_symbol(self, icon):
        if self.symbol != icon:
            self.symbol = icon
            self.update()

    def set_active(self, val):
        self.setCheckable(True)
        self.setChecked(val)

    def _over(self, target):
        old = self.level
        def step(value):
            self.level = old+(target-old)*value
            self.update()
        animate(self, step)

    def enterEvent(self, e):
        self._over(1.)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._over(0.)
        super().leaveEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dark = self.kind in ("dark", "glass", "control", "cyan")
        kind = self.kind if not self.isChecked() else ("cyan" if dark else "primary")
        bg, hover, stroke, fg = {
            "primary": ("#067CAD", "#066592", "#067CAD", WHITE),
            "cyan": (CYAN, "#B2EDFF", CYAN, NIGHT),
            "dark": ("#142F43", "#24516C", "#34556C", WHITE),
            "glass": (NIGHT, "#173C53", "#385667", CYAN),
            "control": ("#102537", "#204861", "#102537", "#D5E6F3"),
            "light": (WHITE, "#DDF3FC", "#BCD3E1", DEEP),
            "danger": ("#BD302E", "#9E2523", "#BD302E", WHITE),
            "caution": ("#FAC457", "#FFD788", "#DE982F", NIGHT),
            "alert": ("#FFC7C2", WHITE, "#FFC7C2", "#7A1917"),
            "plain": (SNOW, ICE, SNOW, DEEP),
        }[kind]
        if not self.isEnabled():
            p.setOpacity(.48)
        r = QRectF(self.rect()).adjusted(.7,.7,-.7,-.7)
        p.setPen(QPen(QColor(stroke), EDGE))
        p.setBrush(lerp(bg, hover, 1 if self.isDown() else self.level))
        p.drawPolygon(clip(r, 7 if kind != "control" else 0))
        if self.hasFocus() and self.focusPolicy() != Qt.NoFocus:
            brackets(p, r.adjusted(3,3,-3,-3), fg, 5, 1)
        p.setFont(self.font())
        p.setPen(QColor(fg))
        size = min(19, self.height()-10)
        text = self.text()
        text_w = QFontMetrics(self.font()).horizontalAdvance(text)
        width = text_w + (size+(7 if text else 0) if self.symbol else 0)
        x = round((self.width()-width)/2)
        if self.symbol:
            glyph(p,self.symbol,x,(self.height()-size)/2,size,fg)
            x += size+7
        if text:
            p.drawText(QRectF(x,0,text_w+3,self.height()-1),LEFT,text)


class ChoiceDelegate(QStyledItemDelegate):
    """Единая пара цветов для каждого состояния. Не полагаемся на тему Windows."""
    def __init__(self,parent,dark):
        super().__init__(parent)
        self.dark=dark

    def sizeHint(self,option,index):
        fm=QFontMetrics(font(14))
        return QSize(fm.horizontalAdvance(str(index.data()))+38,34)

    @staticmethod
    def colors(dark,enabled=True,selected=False,hover=False):
        if not enabled:
            return ("#122436","#94a8b8") if dark else ("#f0f3f5","#546779")
        if selected:
            return (CYAN,NIGHT) if dark else ("#075d85",WHITE)
        if hover:
            return ("#25475e",WHITE) if dark else ("#dbf2fc",DEEP)
        return (PANEL,WHITE) if dark else (WHITE,INK)

    def paint(self,p,option,index):
        p.save()
        enabled=bool(option.state & QStyle.State_Enabled)
        current=bool(option.state & QStyle.State_Selected)
        hover=bool(option.state & QStyle.State_MouseOver)
        bg,fg=self.colors(self.dark,enabled,current,hover)
        r=QRectF(option.rect)
        p.fillRect(r,QColor(bg))
        if current and enabled:
            glyph(p,"check",r.right()-24,r.center().y()-8,16,fg)
        draw_text(p,r.adjusted(10,0,-25,0),index.data(),14,fg,"medium" if current else "normal")
        if enabled and option.state & QStyle.State_HasFocus:
            brackets(p,r.adjusted(3,3,-3,-3),fg,4,1)
        p.restore()


class Combo(QComboBox):
    def __init__(self, values, dark=False):
        super().__init__()
        self.setFont(font(14))
        self.setFixedHeight(BUTTON_H)
        self.setCursor(Qt.PointingHandCursor)
        self.dark = dark
        self.setProperty("dark", dark)
        for key, text in values.items():
            self.addItem(text, key)
        self.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.setMaxVisibleItems(8)
        view=QListView()
        self.setView(view)
        view.setMouseTracking(True)
        view.setUniformItemSizes(True)
        view.setTextElideMode(Qt.ElideRight)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setVerticalScrollMode(QListView.ScrollPerPixel)
        view.setObjectName("choiceList")
        view.viewport().setObjectName("choiceSurface")
        view.setItemDelegate(ChoiceDelegate(view,dark))
        self.popup_colors()

    def popup_colors(self):
        view=self.view()
        palette=QPalette()
        for group in (QPalette.Active,QPalette.Inactive,QPalette.Disabled):
            enabled=group!=QPalette.Disabled
            bg,fg=ChoiceDelegate.colors(self.dark,enabled)
            sb,sf=ChoiceDelegate.colors(self.dark,enabled,True)
            for role,value in ((QPalette.Base,bg),(QPalette.Window,bg),(QPalette.AlternateBase,bg),
                               (QPalette.Text,fg),(QPalette.WindowText,fg),(QPalette.ButtonText,fg),
                               (QPalette.Highlight,sb),(QPalette.HighlightedText,sf)):
                palette.setColor(group,role,QColor(value))
        bg,fg=ChoiceDelegate.colors(self.dark)
        sb,sf=ChoiceDelegate.colors(self.dark,selected=True)
        hb,hf=ChoiceDelegate.colors(self.dark,hover=True)
        db,df=ChoiceDelegate.colors(self.dark,False)
        view.setStyleSheet(f"""
            QListView#choiceList, QWidget#choiceSurface {{
                background-color:{bg}; color:{fg}; selection-background-color:{sb};
                selection-color:{sf}; padding:0px; outline:0px; border:0px }}
            QListView#choiceList::item {{background-color:{bg}; color:{fg}; padding:0px}}
            QListView#choiceList::item:hover {{background-color:{hb}; color:{hf}}}
            QListView#choiceList::item:selected, QListView#choiceList::item:selected:!active,
            QListView#choiceList::item:selected:focus {{background-color:{sb}; color:{sf}}}
            QListView#choiceList::item:disabled {{background-color:{db}; color:{df}}}
        """)
        for target in (view,view.viewport()):
            target.setAutoFillBackground(True)
            target.setPalette(palette)

    def showPopup(self):
        if not self.count() or not self.isEnabled():
            return
        screen=QApplication.screenAt(self.mapToGlobal(self.rect().center())) or self.screen()
        bounds=screen.availableGeometry().adjusted(3,3,-3,-3)
        fm=QFontMetrics(font(14,"medium"))
        widest=max(fm.horizontalAdvance(self.itemText(i)) for i in range(self.count()))
        width=min(bounds.width(),max(self.width(),widest+50))
        self.view().setMinimumWidth(max(1,width-2))
        super().showPopup()
        def place():
            if not self.view().isVisible():
                return
            popup=self.view().window()
            popup.setAutoFillBackground(True)
            popup.setPalette(self.view().palette())
            geom=popup.frameGeometry()
            extra_x=geom.width()-popup.width()
            extra_y=geom.height()-popup.height()
            height=min(bounds.height()-extra_y,34*min(self.count(),self.maxVisibleItems())+2)
            p=self.mapToGlobal(self.rect().topLeft())
            low=p.y()+self.height()+2
            y=low if low+height+extra_y<=bounds.bottom() else p.y()-height-extra_y-2
            x=min(max(bounds.left(),p.x()),bounds.right()-width-extra_x+1)
            y=min(max(bounds.top(),y),bounds.bottom()-height-extra_y+1)
            popup.resize(width,height)
            popup.move(x,y)
            self.view().scrollTo(self.view().currentIndex())
        place()
        QTimer.singleShot(0,self,place)
        QTimer.singleShot(220,self,place)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(QPen(QColor(BLUE if self.hasFocus() else "#34556c" if self.dark else "#bad0de"),1))
        p.setBrush(QColor("#142f43" if self.dark else WHITE))
        p.drawRect(self.rect().adjusted(0,0,-1,-1))
        draw_text(p,QRectF(8,0,self.width()-32,self.height()),self.currentText(),14,
                  (WHITE if self.dark else INK) if self.isEnabled() else DIM)
        glyph(p, "down", self.width()-23, self.height()/2-8, 16, CYAN if self.dark else DEEP)

    def choose(self, key):
        self.setCurrentIndex(self.findData(key))


def configure(app):
    app.setStyle("Fusion")
    app.setEffectEnabled(Qt.UI_AnimateCombo,False)
    app.setFont(font())
    app.setApplicationName("FallGuard")
    app.setProperty("reducedMotion", False)
    palette = app.palette()
    for role, value in [(QPalette.Window, SNOW), (QPalette.Base, WHITE),
                        (QPalette.Text, INK), (QPalette.WindowText, INK),
                        (QPalette.ButtonText, INK), (QPalette.Highlight, DEEP),
                        (QPalette.HighlightedText, WHITE)]:
        palette.setColor(role,QColor(value))
    app.setPalette(palette)
    app.setStyleSheet("""
        QToolTip {color:#eefaff; background:#12374e; border:1px solid #347395; padding:6px}
        QLineEdit,QComboBox,QSpinBox,QPlainTextEdit {border:1px solid #bad0de; padding:5px 9px;
            color:#172b3b; background:#ffffff; selection-background-color:#096590; selection-color:white}
        QComboBox {padding-right:25px; combobox-popup:0}
        QComboBox[dark="true"] {background:#142f43; color:#f6fcff; border:1px solid #34556c}
        QComboBox::drop-down {width:23px; border:none}
        QComboBox::down-arrow {image:none; width:0px; height:0px}
        QLineEdit:focus,QComboBox:focus,QPlainTextEdit:focus {border:1px solid #009add}
        QTableWidget {border:0; background:#fff; color:#172b3b; gridline-color:#e0eaf0;
            alternate-background-color:#f5f9fc; selection-background-color:#d8f1fc;
            selection-color:#14577a; outline:none}
        QHeaderView::section {padding:8px; border:none; border-bottom:1px solid #bdceda;
            background:#e9f1f7; color:#1e415b; font-weight:600; text-align:left}
        QScrollArea {border:none; background:transparent}
        QScrollBar:vertical {background:#e5edf3; width:7px; margin:0}
        QScrollBar:horizontal {background:#e5edf3; height:7px; margin:0}
        QScrollBar::handle {background:#90adbf; min-height:24px; min-width:24px}
        QScrollBar::add-line,QScrollBar::sub-line {width:0px; height:0px}
        QCheckBox {spacing:10px; color:#172b3b; padding:3px}
        QCheckBox::indicator {width:18px; height:18px; border:1px solid #8eafc5; background:#fff}
        QCheckBox::indicator:checked {background:#137ea7; border:3px double white}
        QMenu {background:#fff; color:#172b3b; padding:5px; border:1px solid #c8dce8}
        QMenu::item {padding:8px 18px}
        QMenu::item:selected {background:#daf3ff; color:#14577a}
        QMenu::item:disabled {color:#778fa2}
        QMenu::separator {height:1px; background:#daebf6; margin:4px 12px}
        QProgressBar {height:4px; border:none; background:#e0ecf4}
        QProgressBar::chunk {background:#00a8e8}
    """)


def timecode(ms, full=True):
    if ms is None:
        return "—"
    sec, small = divmod(max(0, int(ms)), 1000)
    minutes, s = divmod(sec, 60)
    hours, m = divmod(minutes, 60)
    prefix = f"{hours}:" if hours else ""
    return prefix+f"{m:02d}:{s:02d}"+(f",{small:03d}" if full else "")


def dec(v, digits=1):
    return "—" if v is None else f"{v:.{digits}f}".replace(".", ",")


def cross(p, x, y, color, size=4):
    p.setPen(QPen(QColor(color), 1))
    p.drawLine(QPointF(x-size,y), QPointF(x+size,y))
    p.drawLine(QPointF(x,y-size), QPointF(x,y+size))


def draw_text(p, box, text, px, color, face="normal", align=LEFT, tracking=0):
    p.setPen(QColor(color))
    p.setFont(font(px,face,tracking))
    result = p.fontMetrics().elidedText(str(text), Qt.ElideRight, max(0, int(box.width())))
    p.drawText(box, align, result)


class Edge(QWidget):
    """Фон из полупрозрачных граней без заимствованных иллюстраций."""
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h = self.width(),self.height()
        p.fillRect(self.rect(), QColor(SNOW))
        p.setPen(Qt.NoPen)
        for c, a, points in ((WHITE,160, (0,0,w*.45,0,w*.22,h*.87,0,h*.32)),
                             (WHITE,195, (w*.73,0,w,0,w,h*.66)),
                             (BLUE,10, (w*.55,h,w*.72,h*.42,w*.93,h)),
                             (BLUE,9, (w*.61,h*.8,w*.67,h,w*.48,h)),
                             (BLUE,7, (w*.81,0,w*.94,h*.37,w,0))):
            p.setBrush(alpha(c,a))
            p.drawPolygon(poly(*points))
        for x,y in ((w*.73,h*.1),(w*.9,h*.44),(w*.95,h*.93)):
            cross(p,x,y,"#bed5e0",4)


class Brand(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(82)
        self.dark = False

    def paintEvent(self, e):
        p = QPainter(self)
        compact = self.width() < 130
        wordmark(p, (self.width()-34)/2 if compact else 18, 22, 36, self.dark, compact)
        p.fillRect(14, self.height()-1, self.width()-28, 1, QColor("#243e52" if self.dark else LINE))


class NavButton(Button):
    def __init__(self, name, icon, n, action):
        super().__init__(name,action,icon,hint=name.capitalize(),height=42)
        self.n = n
        self.dark = self.selected = False
        self.phase = 0.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(52,self.height())

    def mark(self, active, dark):
        self.dark = dark
        if self.selected != active:
            self.selected = active
            def step(value):
                self.phase = value
                self.update()
            animate(self, step, FADE_MS)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        compact = w < 130
        c = CYAN if self.dark else "#006b99"
        r = QRectF(2,2,w-4,h-4)
        if self.selected:
            p.setPen(Qt.NoPen)
            p.setBrush(alpha(BLUE, 42 if self.dark else 26))
            p.drawPolygon(clip(r))
            p.setBrush(QColor(BLUE))
            p.drawPolygon(poly(2,2,6,2,6,h-10,2,h-4))
            p.setBrush(alpha(BLUE,20))
            p.drawPolygon(poly(w-44,h-2,w-22,2,w-10,2,w-28,h-2))
            brackets(p,r,c,3+7*self.phase,1.1)
        elif self.level > 0:
            p.fillRect(r, alpha(BLUE, round(26*self.level)))
        if self.hasFocus() and self.window().focusWidget() is self:
            brackets(p,r.adjusted(3,3,-3,-3),c,5,1.2)
        color = c if self.selected else ("#aac0d1" if self.dark else TEXT)
        glyph(p,self.symbol,(w-20)/2 if compact else 13,(h-20)/2,20,color)
        if not compact:
            draw_text(p,QRectF(43,0,w-46,h),self.text(),13,color,"medium",tracking=.22)


class Rail(QWidget):
    NAMES = ("МОНИТОРИНГ", "ПРОИСШЕСТВИЯ", "АНАЛИТИКА", "НАБЛЮДАЕМЫЕ ЛИЦА",
             "КАМЕРЫ", "УВЕДОМЛЕНИЯ", "НАСТРОЙКИ", "ДИАГНОСТИКА")
    SYMBOLS = ("monitor","events","chart","people","camera","bell","settings","diag")

    def __init__(self, go):
        super().__init__()
        self.go = go
        self.dark = self.compact = False
        self.alerts = 0
        self.active_camera = False
        self.setFixedWidth(224)
        col = layout(self,vertical=True,pad=(8,0,8,7),gap=3)
        self.brand = Brand()
        col.addWidget(self.brand)
        col.addSpacing(8)
        self.buttons = []
        for i,(name,icon) in enumerate(zip(self.NAMES,self.SYMBOLS)):
            btn = NavButton(name,icon,i,lambda n=i: go(n))
            self.buttons.append(btn)
            col.addWidget(btn)
        col.addStretch()
        self.hot = Button("",lambda: go(1),"warning","danger",hint="Сигналы без решения",height=34)
        self.hot.hide()
        col.addWidget(self.hot)
        self.live = Button("",lambda: go(0),"camera","dark",hint="Вернуться к активной камере",height=34)
        self.live.hide()
        col.addWidget(self.live)
        self.foot = QWidget()
        col.addWidget(self.foot)
        self.foot.setFixedHeight(56)

    def adapt(self, narrow, low):
        self.compact = narrow
        self.setFixedWidth(68 if narrow else 224)
        self.brand.setFixedHeight(66 if low else 82)
        for b in self.buttons:
            b.setFixedHeight(36 if low else 45)
        self.foot.setFixedHeight(2 if low else 56)
        self.indicators(self.alerts,self.active_camera)
        self.update()

    def indicators(self, alarms, live):
        self.alerts, self.active_camera = alarms, live
        self.hot.setVisible(bool(alarms))
        self.hot.setText("" if self.compact else f"Без решения   {alarms}")
        self.live.setVisible(live)
        self.live.setText("" if self.compact else "Камера активна")
        self.update()

    def mark(self,index):
        self.dark = self.brand.dark = index==0
        self.brand.update()
        for i,b in enumerate(self.buttons):
            b.mark(i==index,self.dark)
        self.update()

    def paintEvent(self, event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        p.fillRect(self.rect(), QColor("#0a1a29" if self.dark else WHITE))
        p.fillRect(w-1,0,1,h,QColor("#284056" if self.dark else LINE))
        if not self.compact and h>=630:
            p.setBrush(alpha(BLUE,14))
            p.setPen(Qt.NoPen)
            p.drawPolygon(poly(0,h-185,117,h,0,h))
            p.setBrush(alpha(CYAN,13))
            p.drawPolygon(poly(0,h-132,205,h,78,h))
            draw_text(p,QRectF(20,h-48,w-28,28),"АНАЛИЗ НА УСТРОЙСТВЕ",11,
                      MUTED if self.dark else DIM,"medium",tracking=1.3)


class Heading(QWidget):
    def __init__(self, text, index, subtitle):
        super().__init__()
        self.title, self.index, self.sub = text, index, subtitle
        self.setFixedHeight(80)

    def paintEvent(self,e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w=self.width()
        p.fillRect(0,4,w,1,QColor(LINE))
        p.fillRect(0,2,5,5,QColor(DEEP))
        p.fillRect(w-121,4,115,1,QColor(BLUE))
        draw_text(p,QRectF(0,9,w-100,43),self.title,32,INK,"thin")
        draw_text(p,QRectF(0,52,w-25,24),self.sub,14,TEXT,"medium")
        draw_text(p,QRectF(w-74,8,70,43),f"{self.index:02d}",30,DEEP,"display",RIGHT)
        p.setPen(QPen(QColor(BLUE),1.2))
        p.drawLine(w-58,44,w-42,14)


class Page(Edge):
    def __init__(self, index, title, sub):
        super().__init__()
        self.col = layout(self,vertical=True,pad=(26,18,26,22),gap=16)
        self.col.addWidget(Heading(title,index,sub))

    def refresh(self):
        pass

    def resizeEvent(self, event):
        compact=self.height()<585 or self.width()<810
        self.col.setContentsMargins(*(14,6,14,9) if compact else (26,18,26,22))
        self.col.setSpacing(9 if compact else 16)
        super().resizeEvent(event)
