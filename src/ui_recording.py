"""Чтение разрешённой локальной записи происшествия без повторного анализа и отправки."""

from contextlib import closing
import queue
import threading
import time
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QSizePolicy
from design import Button, DEEP, INK, PANEL, TEXT, label, layout, timecode


class ClipDialog(QDialog):
    def __init__(self,owner,key):
        super().__init__(owner)
        self.owner=owner
        self.key=key
        self.setWindowTitle("FallGuard  /  Запись происшествия")
        self.setModal(True)
        self.resize(min(810,owner.width()-50),min(568,owner.height()-60))
        self.setMinimumSize(480,330)
        col=layout(self,vertical=True,pad=14,gap=9)
        self.heading=label(f"Запись происшествия № {key}",21,INK,"thin")
        col.addWidget(self.heading)
        self.view=QLabel("Проверка записи…")
        self.view.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.view.setAlignment(Qt.AlignCenter)
        self.view.setStyleSheet("background:"+PANEL+";color:#ffffff")
        self.view.setWordWrap(True)
        col.addWidget(self.view,1)
        self.meta=label("Воспроизведение без анализа и уведомлений",14,DEEP,wrap=True)
        col.addWidget(self.meta)
        line=layout(gap=8)
        col.addLayout(line)
        self.pause=Button("Пауза",self.toggle,"pause")
        self.again=Button("Сначала",self.play,"restart")
        self.pause.setEnabled(False)
        self.clock=label("—",14,TEXT,"mono")
        line.addWidget(self.pause)
        line.addWidget(self.again)
        line.addWidget(self.clock)
        line.addStretch()
        line.addWidget(Button("Закрыть",self.reject,"close","primary"))
        self.stop=None
        self.timer=QTimer(self)
        self.timer.setInterval(12)
        self.timer.timeout.connect(self.tick)
        self.owner.media.changed.connect(self.policy_changed)
        self.finished.connect(self.tear_down)
        self.content=None
        self.closed=False
        self.image=None
        self.play()

    def policy_changed(self,state):
        if self.content=="original" and (state["private"] or state["local"]!="original"):
            self.reject()

    def tear_down(self,*_):
        self.closed=True
        if self.stop:
            self.stop.set()
        self.timer.stop()
        self.view.clear()
        self.image=None
        self.pending=None

    def closeEvent(self,event):
        self.tear_down()
        super().closeEvent(event)

    def toggle(self):
        if self.paused:
            if self.start is not None:
                self.start+=time.monotonic()-self.paused
            self.paused=None
            self.pause.setText("Пауза")
            self.pause.set_symbol("pause")
        else:
            self.paused=time.monotonic()
            self.pause.setText("Продолжить")
            self.pause.set_symbol("play")

    def play(self):
        if self.stop:
            self.stop.set()
        stop=self.stop=threading.Event()
        frames=self.frames=queue.Queue(maxsize=3)
        self.timer.stop()
        self.paused=self.start=self.pending=None
        self.pause.setText("Пауза")
        self.pause.set_symbol("pause")
        self.pause.setEnabled(False)
        self.image=None
        self.view.setText("Загрузка…")
        key=self.key

        def resolve(db):
            import incident_media
            return incident_media.playback_path(db,key),incident_media.info(db,key)

        def put(value):
            while not stop.is_set():
                try:
                    frames.put(value,timeout=.1)
                    break
                except queue.Full:
                    continue

        def decode(path):
            from media import video
            with closing(video(path)) as clip:
                for _,ms,data in clip:
                    if stop.is_set():
                        return
                    put((ms,data))
            put(None)

        def ready(result):
            if self.closed or stop.is_set():
                return
            path,info=result
            self.content=info["content"]
            if self.content=="original" and self.owner.monitor.mode=="privacy":
                self.reject()
                return
            self.duration=info["duration_ms"]
            kind="Только скелет" if self.content=="skeleton" else "Исходное видео"
            self.meta.setText(f"{kind}   /   {info['label']}   /   Момент тревоги в клипе {timecode(info['trigger_ms'])}")
            self.owner.jobs.work(lambda:decode(path),reject=problem,name="Чтение записи происшествия")
            self.timer.start()

        def problem(_message):
            if not self.closed and not stop.is_set():
                self.timer.stop()
                self.view.setText("Фрагмент недоступен. Проверьте срок хранения, разрешения и кодек.")
                self.pause.setEnabled(False)

        self.owner.jobs.sql(resolve,ready,problem)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if getattr(self,"image",None):
            self.update_frame()

    def update_frame(self):
        self.view.setPixmap(QPixmap.fromImage(self.image).scaled(self.view.size(),Qt.KeepAspectRatio,Qt.SmoothTransformation))

    def tick(self):
        if self.paused:
            return
        if self.pending is None:
            try:
                self.pending=self.frames.get_nowait()
            except queue.Empty:
                return
            if self.pending is None:
                self.timer.stop()
                self.pause.setEnabled(False)
                return
        ms,frame=self.pending
        if self.start is None:
            self.start=time.monotonic()-ms/1000
            self.pause.setEnabled(True)
        if time.monotonic()<self.start+ms/1000:
            return
        self.pending=None
        frame=frame.copy()
        self.image=QImage(frame.data,frame.shape[1],frame.shape[0],frame.strides[0],QImage.Format_BGR888).copy()
        self.clock.setText(f"{timecode(ms)} / {timecode(self.duration)}")
        self.update_frame()
