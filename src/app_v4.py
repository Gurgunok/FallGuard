"""FallGuard. Рабочее окно Qt. Данные и обработчики доступны через фоновые задания."""

import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize, QLocale
from PySide6.QtGui import QCursor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QMessageBox, QSizePolicy, QStackedWidget, QWidget)

from arguments import Parser
from design import (BLUE, DEEP, FADE_MS, INK, NIGHT, WHITE, Button, Rail, animate,
                    configure, font, label, layout, wordmark)
from journal import DEFAULT_DB
from ui_history import AnnotationDialog, Annotations, Details, History
from ui_jobs import Jobs, Session
from ui_monitor import Monitor,PendingBanner,WhyDialog
from ui_notify import Notifications
from ui_pages import Analytics, Batch, Cameras, Diagnostics, People, Settings
from ui_policy import Policy

ROOT=Path(__file__).resolve().parents[1]
URFD=ROOT/"input/video/URFD/demo/fall-01.mp4"


class Stack(QStackedWidget):
    def sizeHint(self):
        return QSize(800,500)

    def minimumSizeHint(self):
        return QSize(600,365)


def arguments(argv=None):
    p=Parser(description="FallGuard • локальное наблюдение и анализ видеозаписей")
    g=p.add_mutually_exclusive_group()
    g.add_argument("video",type=Path,nargs="?",metavar="ВИДЕО",help="путь к локальному файлу")
    g.add_argument("--webcam",action="store_true",help="настройка камеры без захвата")
    g.add_argument("--telegram-setup",action="store_true",help="мастер подключения Telegram")
    g.add_argument("--urfd",action="store_true",help="открыть подготовленный пример URFD")
    g.add_argument("--demo",action="store_true",help="внутренняя проверка на синтетических координатах")
    p.add_argument("--camera-index",type=int,default=0,metavar="N",help="индекс веб-камеры OpenCV")
    p.add_argument("--db",type=Path,default=DEFAULT_DB,metavar="ФАЙЛ",help="локальный журнал SQLite")
    p.add_argument("--check",action="store_true",help="изолированная проверка с автовыходом без внешних отправок")
    p.add_argument("--legacy",action="store_true",help="открыть прежнюю панель Tk")
    args=p.parse_args(argv)
    args.explicit_camera=any(v=="--camera-index" or v.startswith("--camera-index=")
                             for v in (sys.argv[1:] if argv is None else argv))
    if not 0<=args.camera_index<=99 or args.camera_index and not args.webcam:
        p.error("Проверьте номер камеры")
    if args.check and args.db==DEFAULT_DB:
        args.db=Path(":memory:")
    return args


def window_icon(dark):
    from design import BRAND
    ico=BRAND/('dark.ico' if dark else 'light.ico')
    if ico.is_file():
        icon=QIcon(str(ico))
        if not icon.isNull() and icon.availableSizes():
            return icon
    icon=QIcon()
    for edge in (16,20,24,32,40,48,64,96,128,256):
        pix=QPixmap(edge,edge)
        pix.fill(Qt.transparent)
        p=QPainter(pix)
        wordmark(p,0,0,edge,dark,True)
        p.end()
        icon.addPixmap(pix)
    return icon


def application():
    if sys.platform=="win32" and QApplication.instance() is None:
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FallGuard.Desktop")
        except (AttributeError,OSError):
            pass
    qt=QApplication.instance() or QApplication([sys.argv[0]])
    QLocale.setDefault(QLocale(QLocale.Russian,QLocale.Russia))
    configure(qt)
    qt.setWindowIcon(window_icon(qt.styleHints().colorScheme()==Qt.ColorScheme.Dark))
    return qt


class Window(QMainWindow):
    def __init__(self,args):
        super().__init__()
        self.qt=QApplication.instance()
        self.args=args
        self.root=ROOT
        self.session=None
        self.rows=[]
        self.annotations=[]
        self.quitting=False
        self.small_nav=False
        self.exit_code=0
        self.index=0
        self.export_stop=None
        self.export_kind=None
        self.ready=False
        self.request=0
        self.syncing=False
        self.refresh_requested=False
        self.revision=0
        self.last_camera=None
        self.notice_id=0
        self.original_size=None
        self.setWindowTitle("FallGuard   /   Мониторинг")
        self.setMinimumSize(820,428)
        visible=self.qt.primaryScreen().availableGeometry()
        self.resize(min(1536,visible.width()-32),min(900,visible.height()-48))
        self.jobs=Jobs(args.db,args.check or args.demo)
        self.media=Policy(self)
        self.jobs.error.connect(self.error)
        self.jobs.frame.connect(self.show_frame,Qt.QueuedConnection)
        self.jobs.progress.connect(self.progress,Qt.QueuedConnection)
        self.jobs.ended.connect(self.finished,Qt.QueuedConnection)
        body=QWidget()
        self.setCentralWidget(body)
        self.shell=layout(body,gap=0)
        self.rail=Rail(self.go)
        self.shell.addWidget(self.rail)
        workspace=layout(vertical=True,gap=0)
        self.shell.addLayout(workspace,1)
        self.banner=PendingBanner(self)
        workspace.addWidget(self.banner)
        self.stack=Stack()
        workspace.addWidget(self.stack,1)
        self.monitor=Monitor(self)
        self.pages=[self.monitor,History(self),Analytics(self),People(self),Cameras(self,args.camera_index),
                    Notifications(self),Settings(self),Diagnostics(self),Batch(self),Annotations(self),Details(self)]
        for page in self.pages:
            self.stack.addWidget(page)
        self.toast=label("",14,WHITE,"medium")
        self.toast.setParent(body)
        self.toast.setAlignment(Qt.AlignCenter)
        self.toast.setStyleSheet("color:#f5fbff; background:#0d4765; padding:9px 18px; border-left:3px solid #65d9ff")
        self.toast.hide()
        self.poll=QTimer(self)
        self.poll.timeout.connect(self.refresh)
        self.poll.start(1400)
        self.health_clock=QTimer(self)
        self.health_clock.timeout.connect(self.check_connection)
        self.health_clock.start(230)
        self.shortcuts=[]
        self.keys()
        self.go(4 if args.webcam else 5 if args.telegram_setup else 0)
        self.jobs.sql(lambda db:True,self.boot,self.database_error)

    def boot(self,_):
        self.ready=True
        self.media.request()
        self.refresh()
        a=self.args
        if a.webcam or a.telegram_setup:
            if a.check:
                print("Готов выбор камеры без съёмки." if a.webcam else
                      "Открыт раздел Telegram. Реальная связь не проверялась.",flush=True)
                QTimer.singleShot(450,self.close)
        elif a.video:
            self.begin("upload",a.video)
        elif a.urfd:
            self.begin("demo",URFD)
        elif a.demo:
            self.begin("synthetic",None)
        elif a.check:
            print("Мониторинг готов. Захват и анализ не запускались.",flush=True)
            QTimer.singleShot(360,self.close)

    def database_error(self,message):
        self.exit_code=1
        self.error(message)
        if self.args.check:
            QTimer.singleShot(60,self.close)

    def keys(self):
        def bind(keys,fn,monitor=True):
            shortcut=QShortcut(QKeySequence(keys),self.monitor if monitor else self)
            if monitor:
                shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda:fn() if self.index==0 or not monitor else None)
            self.shortcuts.append(shortcut)
        bind("Ctrl+O",self.choose,False)
        bind("F11",self.fullscreen,False)
        bind("Esc",self.back,False)
        bind("Home",self.restart)
        bind("Left",lambda:self.skip(-5000))
        bind("Right",lambda:self.skip(5000))
        bind("Alt+Left",lambda:self.step(-1))
        bind("Alt+Right",lambda:self.step(1))
        bind("J",self.jump)
        bind("M",self.annotate)
        for i in range(8):
            bind(f"Ctrl+{i+1}",lambda j=i:self.go(j),False)

    def keyPressEvent(self,e):
        # Прямые клавиатурные события также приходят при встраивании панели и
        # на тестовой поверхности Windows без активного системного окна.
        if self.index==0:
            k=e.key()
            if k in (Qt.Key_Right,Qt.Key_Left) and e.modifiers()==Qt.AltModifier:
                self.step(1 if k==Qt.Key_Right else -1)
                return
            if e.modifiers()==Qt.NoModifier:
                mapping={Qt.Key_Space:self.pause, Qt.Key_Home:self.restart,
                         Qt.Key_Right:lambda:self.skip(5000), Qt.Key_Left:lambda:self.skip(-5000),
                         Qt.Key_J:self.jump,Qt.Key_M:self.annotate,ord("О"):self.jump,ord("Ь"):self.annotate}
                if k in mapping:
                    mapping[k]()
                    return
        super().keyPressEvent(e)

    def resizeEvent(self,e):
        super().resizeEvent(e)
        if hasattr(self,"rail"):
            self.adapt()

    def adapt(self):
        self.rail.adapt(self.small_nav or self.width()<1160,self.height()<620)

    def compact(self,val):
        self.small_nav=val
        self.adapt()

    def go(self,index):
        change=index!=self.index
        if index and self.isFullScreen():
            self.fullscreen()
        self.index=index
        self.stack.setCurrentIndex(index)
        tab={8:2,9:1,10:1}.get(index,index)
        self.rail.mark(tab)
        self.setWindowTitle(f"FallGuard   /   {self.rail.NAMES[tab].capitalize()}")
        page=self.pages[index]
        if index:
            page.refresh()
        if change and index and not self.qt.property("reducedMotion"):
            fx=QGraphicsOpacityEffect(page)
            fx.setOpacity(.9)
            page.setGraphicsEffect(fx)
            def reveal(t):
                if page.graphicsEffect() is fx:
                    fx.setOpacity(.9+.1*t)
                    if t>=1:
                        page.setGraphicsEffect(None)
            animate(page,reveal,FADE_MS)
        if index==0:
            self.monitor.setFocus()

    def back(self):
        if self.isFullScreen():
            self.fullscreen()
        elif self.index:
            self.go({8:2,9:1,10:1}.get(self.index,0))

    def fullscreen(self):
        if self.isFullScreen():
            self.rail.show()
            if self.was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
                if self.original_size:
                    self.restoreGeometry(self.original_size)
            self.monitor.full.set_symbol("fullscreen")
        else:
            if self.index:
                self.go(0)
            self.was_maximized=self.isMaximized()
            self.original_size=self.saveGeometry()
            self.rail.hide()
            self.monitor.full.set_symbol("exit")
            self.showFullScreen()

    def notice(self,text):
        self.notice_id+=1
        current=self.notice_id
        self.toast.setText(self.toast.fontMetrics().elidedText(text,Qt.ElideRight,self.width()-95))
        self.toast.adjustSize()
        self.toast.move((self.width()-self.toast.width())//2,8)
        self.toast.raise_()
        self.toast.show()
        QTimer.singleShot(3900,lambda:self.toast.hide() if current==self.notice_id else None)

    def error(self,text):
        if self.args.check:
            print("Ошибка проверки. "+text,file=sys.stderr,flush=True)
            self.exit_code=1
        self.notice(text)

    def refresh(self):
        if self.quitting:
            return
        if self.syncing:
            self.refresh_requested=True
            return
        self.syncing=True
        self.refresh_requested=False
        origin=self.session.origin if self.session else "upload"
        def query(db):
            mode=db.delivery_mode(origin)
            return list(map(dict,db.entries())),list(map(dict,db.annotations())),mode
        def render(snapshot):
            self.syncing=False
            self.rows,self.annotations,service=snapshot
            self.monitor.rows=self.rows
            self.monitor.signals.service=service
            self.banner.bind(self.rows,self.session)
            self.monitor.rebind()
            self.indicators()
            if self.index:
                self.pages[self.index].refresh()
            if self.refresh_requested:
                self.refresh()
        def failed(message):
            self.syncing=False
            self.error(message)
        self.jobs.sql(query,render,failed)

    def indicators(self):
        live=bool(self.session and self.session.camera and self.monitor.active)
        active=live and not self.monitor.stale and self.monitor.packet is not None
        self.rail.hot.kind=("caution" if self.banner.row and self.banner.row.get("kind")=="low" else "danger")
        self.rail.hot.update()
        self.rail.indicators(sum(1 for r in self.rows if not r["mark"]),live)
        if live and not active:
            self.rail.live.setText("" if self.rail.compact else "Нет свежего кадра")
            self.rail.live.setToolTip("Камера • нет свежего кадра")
        elif active:
            self.rail.live.setToolTip("Вернуться к активной камере")

    def history(self,key):
        details=self.pages[10]
        details.select_record(key)
        self.go(10)

    def explain(self,key):
        if key is not None:
            self.reason=WhyDialog(self,key)
            self.reason.open()

    def mark(self,key,code):
        if key is not None:
            self.jobs.sql(lambda db:db.mark(key,code),lambda _:self.refresh())

    def annotate(self,row=None):
        s=self.session
        if row:
            run,ms,key=row["run_id"],row["first_ms"],row["id"]
        elif s and self.monitor.packet is not None:
            if not s.camera and not s.paused:
                self.pause()
            run,ms,key=s.run_id,self.monitor.packet.item.ms,None
        else:
            self.notice("Сначала выберите кадр для разметки.")
            return
        dialog=AnnotationDialog(self,run,ms,key)
        dialog.exec()
        dialog.deleteLater()

    def choose(self,origin="upload"):
        file=QFileDialog.getOpenFileName(self,"Выберите локальный видеофайл","",
             "Видео (*.mp4 *.avi *.mkv *.mov *.webm *.m4v *.mpg *.mpeg *.mts *.m2ts *.wmv);;Все файлы (*)")[0]
        if file:
            self.begin(origin,Path(file))

    def begin(self,origin,source,*,device_id=None,device_name=None,auto_reconnect=False,
              timeout=5,keep_privacy=False,example_title=None):
        if self.media.pending:
            self.notice("Сохраняются разрешения. Повторите запуск после обновления.")
            return
        self.request+=1
        request=self.request
        if self.session:
            self.session.close()
        self.session=s=Session(self.jobs,origin,source,self.args.check)
        if origin=="demo" and example_title:
            s.name=example_title
        s.speed=self.monitor.speed.currentData() if s.file else 1.
        if s.camera:
            s.device_id=device_id
            s.auto_reconnect=bool(device_id and auto_reconnect)
            s.timeout=timeout
            if device_name:
                s.name=str(device_name)
            if not keep_privacy:
                self.set_mode("privacy",persist=False)
        self.go(0)
        self.monitor.set_source(s)
        self.banner.bind(self.rows,s)
        self.indicators()
        self.monitor.setFocus()
        def start():
            if self.request!=request or self.quitting:
                return
            if s.camera and self.last_camera and self.last_camera.is_alive():
                self.monitor.state_text="Завершение прошлого сеанса"
                self.monitor.relabel()
                QTimer.singleShot(80,start)
                return
            s.start()
            if s.camera:
                self.last_camera=s.thread
        if (s.camera or s.file) and not self.args.check:
            self.media.change(after=start,private=self.monitor.mode=="privacy")
        else:
            start()

    def stop_camera(self):
        if self.session and self.session.camera:
            self.request+=1
            self.session.close()
            self.session=None
            self.monitor.set_source(None)
            self.monitor.state_text="Остановлено вручную"
            self.monitor.relabel()
            self.indicators()
            if self.index==4:
                self.pages[4].refresh()

    def show_frame(self,s,packet):
        try:
            if s is not self.session or self.quitting:
                return
            if s.camera and self.check_connection() in ("gap","disconnected","reconnecting"):
                return
            self.monitor.present(packet)
            if s.camera:
                self.indicators()
            if packet.actions:
                self.refresh()
        finally:
            s.free.release()

    def progress(self,s,code):
        if self.quitting or s is not self.session:
            return
        if code=="health":
            self.check_connection()
        elif code=="started":
            self.refresh()
        elif code=="eof":
            self.monitor.state_text="Просмотр завершён"
            self.monitor.timeline.update_time(s.current_ms,s.duration)
            self.monitor.controls()
            self.refresh()
        elif code=="seek":
            self.monitor.state_text="Восстановление истории"
            self.monitor.relabel()

    def check_connection(self):
        s=self.session
        if not s or not s.camera or not self.monitor.active:
            return None
        health=getattr(s,"health",None)
        if health is None:
            return None
        snapshot=health.snapshot()
        state=snapshot["state"]
        self.monitor.connection(state,snapshot.get("age"))
        self.indicators()
        return state

    def finished(self,s,error):
        if self.quitting or s is not self.session:
            return
        if error:
            self.monitor.error(error)
            self.exit_code=1
        else:
            self.monitor.active=False
            self.monitor.state_text="Просмотр завершён"
            self.monitor.controls()
        self.indicators()
        self.refresh()
        if self.args.check:
            print(f"Источник: {s.name}. Измерений: {s.n}. Поз: {s.known}. "
                  f"Тревог: {s.alarms}. Предупреждений о низкой позе: {s.low_warnings}. "
                  f"Итог: {error or 'завершено'}",flush=True)
            QTimer.singleShot(180,self.close)

    def pause(self):
        s=self.session
        if not s or s.camera:
            return
        if not self.monitor.active:
            if s.origin=="synthetic":
                self.begin(s.origin,s.source)
            return
        if s.finished:
            self.restart()
            return
        s.paused=not s.paused
        if s.paused:
            s.store_progress()
        self.monitor.state_text="Пауза" if s.paused else "Воспроизведение"
        self.monitor.controls()

    def speed(self,rate):
        if self.session and self.session.file and rate:
            self.session.speed=float(rate)

    def step(self,delta):
        if self.session and self.session.file and self.monitor.packet:
            self.session.step(delta)
            self.monitor.controls()

    def restart(self):
        if self.session and self.session.file and self.monitor.packet:
            self.session.restart()
            self.monitor.controls()

    def seek(self,ms):
        if self.session and self.session.file and self.monitor.packet:
            self.session.paused=True
            self.session.seek(ms)
            self.monitor.controls()

    def skip(self,ms):
        if self.monitor.packet:
            self.seek(self.monitor.packet.item.ms+ms)

    def jump(self):
        markers=sorted(self.monitor.timeline.markers)
        if self.monitor.packet and markers:
            now=self.monitor.packet.item.ms
            self.seek(next((v for v in markers if v>now),markers[0]))

    def set_mode(self,mode,persist=True):
        if not mode or mode==self.monitor.mode:
            return
        if mode=="privacy" and self.export_stop and self.export_kind=="overlay":
            self.export_stop.set()
        self.monitor.mode=mode
        self.monitor.display.choose(mode)
        v=self.monitor.video
        v.set_item(v.item,mode,v.info,v.error)
        if persist:
            self.media.change(private=mode=="privacy")

    def export(self):
        if self.export_stop:
            self.export_stop.set()
            return
        s=self.session
        if not s or not s.file:
            return
        menu=QMenu(self)
        privacy=menu.addAction("MP4  /  Только скелет")
        overlay=menu.addAction("MP4  /  Видео с ориентирами")
        overlay.setEnabled(self.monitor.mode!="privacy")
        csv=menu.addAction("CSV  /  Признаки и координаты")
        b=self.monitor.export
        choice=menu.exec(b.mapToGlobal(b.rect().bottomLeft()))
        if choice not in (privacy,overlay,csv):
            return
        if choice is overlay:
            question=QMessageBox(QMessageBox.Warning,"Подтверждение экспорта",
                     "В копии останутся исходное изображение и лица. "
                     "Сохраняйте запись только при наличии согласия.",parent=self)
            ok=question.addButton("Сохранить копию",QMessageBox.AcceptRole)
            question.addButton("Отмена",QMessageBox.RejectRole)
            question.exec()
            if question.clickedButton() is not ok:
                return
        suffix="csv" if choice is csv else "mp4"
        path=QFileDialog.getSaveFileName(self,"Экспорт анализа","Результат."+suffix,
                                        "Таблица (*.csv)" if choice is csv else "Видео (*.mp4)")[0]
        if path:
            self.write_export(path,"csv" if choice is csv else "privacy" if choice is privacy else "overlay",s.source)

    def write_export(self,path,kind,source):
        from playback import Playback
        if kind=="overlay" and (self.monitor.mode=="privacy" or self.media.current["private"]):
            self.notice("В режиме приватности доступен экспорт только со скелетом.")
            return
        self.export_stop=stop=threading.Event()
        self.export_kind=kind
        self.monitor.export.setText("Отменить")
        self.monitor.export.set_symbol("stop")
        options=dict(self.session.low_options) if self.session and self.session.file else None
        def write():
            with Playback(source,stop=stop,low_options=options) as p:
                return p.export_csv(path,stop) if kind=="csv" else p.export_video(path,kind,stop)
        def done(text):
            self.monitor.export.setText("Экспорт")
            self.monitor.export.set_symbol("download")
            self.export_stop=None
            self.export_kind=None
            self.notice(text)
        self.jobs.work(write,lambda count:done(f"Экспорт завершён. Сохранено измерений • {count}"),done)

    def closeEvent(self,e):
        self.quitting=True
        self.poll.stop()
        self.health_clock.stop()
        self.request+=1
        if self.session:
            self.session.close()
        detail=self.pages[10]
        if detail.viewer is not None:
            detail.viewer.tear_down()
        self.pages[8].abort()
        if self.export_stop:
            self.export_stop.set()
        if self.pages[5].stop:
            self.pages[5].abort()
        self.jobs.close()
        e.accept()


def main(argv=None):
    args=arguments(argv)
    qt=application()
    window=Window(args)
    window.show()
    qt.exec()
    return window.exit_code


if __name__=="__main__":
    raise SystemExit(main())
