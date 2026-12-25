"""Фоновые задачи окна. Захват, анализ, обмен и SQLite не блокируют отрисовку."""

import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from collections import deque
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal, Slot, Qt

from journal import Journal
from camera_health import Health,register,outage_event


def explanation(exc):
    from telegram_api import BotError
    if isinstance(exc,BotError):
        return str(exc)
    if isinstance(exc, sqlite3.Error):
        return "Не удаётся записать данные. Проверьте доступ к локальному журналу."
    text = str(exc)
    if isinstance(exc, (ValueError, RuntimeError, FileNotFoundError)) and text and "А" <= text[0].upper() <= "Я":
        return text[:260]
    if isinstance(exc, PermissionError):
        return "Нет доступа к файлу. Проверьте папку и права записи."
    if isinstance(exc, ImportError):
        return "Не хватает компонентов программы. Проверьте установку зависимостей."
    return "Операция не завершена. Проверьте источник, временные метки и модель позы."


class Jobs(QObject):
    done = Signal(object, object)
    error = Signal(str)
    frame = Signal(object, object)
    progress = Signal(object, object)
    ended = Signal(object, str)

    def __init__(self, path, simulate):
        super().__init__()
        self.db_tasks = queue.Queue()
        self.simulation = simulate or str(path) == ":memory:"
        self.closing = False
        self.done.connect(self.deliver, Qt.QueuedConnection)
        self.threads = []
        self.database = threading.Thread(target=self._serve, args=(path,), name="Журнал")
        self.database.start()

    @Slot(object, object)
    def deliver(self, fn, value):
        if not self.closing:
            fn(value)

    def _serve(self, path):
        try:
            db = Journal(path, simulation=self.simulation)
            db.__enter__()
            failed = None
        except Exception as exc:
            failed, db = exc, None
        while True:
            job = self.db_tasks.get()
            if job is None:
                break
            fn, result, callback, reject = job
            try:
                if failed is not None:
                    raise failed
                value = fn(db)
                result.set_result(value)
                if callback is not None:
                    self.done.emit(callback, value)
            except Exception as exc:
                result.set_exception(exc)
                if reject:
                    self.done.emit(reject, explanation(exc))
        if db is not None:
            db.close()

    def sql(self, fn, callback=None, reject=True):
        future = Future()
        self.db_tasks.put((fn, future, callback, self.error.emit if reject is True else reject))
        return future

    def work(self, fn, callback=None, reject=None, name="Фоновый расчёт"):
        def execute():
            try:
                value = fn()
                if callback is not None:
                    self.done.emit(callback, value)
            except Exception as exc:
                self.done.emit(reject or self.error.emit, explanation(exc))
        self.threads = [t for t in self.threads if t.is_alive()]
        thread = threading.Thread(target=execute, name=name)
        self.threads.append(thread)
        thread.start()
        return thread

    def close(self):
        self.closing = True
        def finish():
            for thread in self.threads:
                thread.join()
            self.db_tasks.put(None)
            self.database.join()
        threading.Thread(target=finish, name="Закрытие журнала").start()


class Session:
    """У каждой сессии один владелец проигрывателя, короткая очередь и свой отменяемый поток."""
    def __init__(self, jobs, origin, source, check=False):
        self.jobs, self.origin, self.source, self.check = jobs, origin, source, check
        self.camera = origin == "camera"
        self.file = origin in ("upload", "demo")
        self.name = (Path(source).name if self.file else
                     f"Веб-камера № {source}" if self.camera else "Проверка по координатам")
        self.stop = threading.Event()
        self.commands = queue.Queue()
        self.free = threading.BoundedSemaphore(2)
        self.speed = 1.
        self.paused = self.finished = False
        self.run_id = self.media_id = self.thread = None
        self.duration = self.total = self.n = self.known = self.index = self.alarms = 0
        self.low_warnings = 0
        self._seen_falls=set()
        self._seen_low=set()
        self.low_options = dict(seconds=30, demo=False, outbound=False)
        self.max_ms = self.current_ms = self.fps = 0
        self.due = None
        self.first = None
        self._owner=object()
        self.recent=deque(maxlen=200)
        self.recent_known=self.recent_n=0
        self.health=Health(on_change=self._health_event)
        self.timeout=5.
        self.device_id=None
        self.auto_reconnect=False
        self.previous_run=False
        self.replaying=False

    def _health_event(self,state,event,duration):
        run=self.run_id
        if event and run:
            self.jobs.sql(lambda db:outage_event(db,run,event,duration))
        if not self.jobs.closing:
            self.jobs.progress.emit(self,'health')

    def _end_media(self, reason):
        def finish(db):
            if db.media_owner is self._owner:
                db.media.stop(self.run_id,reason)
        if self.run_id and self.origin in ('camera','upload','demo'):
            self._db(finish)

    def start(self):
        self.thread = self.jobs.work(self._run, name="Анализ позы")

    def seek(self, ms):
        if self.file:
            self.commands.put(("seek", max(0, int(ms))))

    def step(self, delta):
        if self.file:
            self.paused = True
            self.commands.put(("step", delta))

    def restart(self):
        if self.file:
            self.commands.put(("restart", 0))
            self.paused = False

    def close(self):
        self.stop.set()
        if self.camera:self.health.stop()

    def store_progress(self):
        state=(self.run_id,self.max_ms,self.n,self.known,self.fps)
        if state[0] and state[2]:
            self.jobs.sql(lambda db:db.update_metrics(*state))

    def _db(self, fn):
        return self.jobs.sql(fn, reject=False).result()

    def _begin(self, identifier=None):
        self.media_id = identifier
        def begin(db):
            if self.stop.is_set():return None
            db.media.stop(reason='Источник изменён')
            db.media_owner=self._owner
            run=db.start(self.name,camera_index=self.source if self.camera else None,
                         origin="test" if self.check else self.origin,media_id=identifier)
            self.previous_run=db.previous_run
            if self.camera:
                self.health.timeout=max(1.,min(60.,float(self.timeout)))
                register(db.db,self.health,run)
            return run
        self.run_id=self._db(begin)
        self.jobs.progress.emit(self, "started")

    def _save(self):
        if self.run_id and self.n:
            self._db(lambda db: db.update_metrics(self.run_id, self.max_ms, self.n, self.known, self.fps))

    def _record(self, events, item=None, jump=False):
        media=not self.check and self.origin in ('camera','upload','demo')
        if not events and not media:
            return []
        def write(db):
            if self.stop.is_set() or self._owner is not db.media_owner:return []
            alerts=[]
            local=jump or self.replaying or self.previous_run or self.check
            result=[]
            for e in events:
                key=db.record(self.run_id,e,local=local,new_alerts=alerts)
                if key is None:
                    continue
                result.append((key,e.ms,e.event))
                if e.event=="alert":
                    self._seen_falls.add(key)
                    self._seen_low.discard(key)
                elif e.event=="low":
                    from journal_low import details
                    state=details(db.db,key)
                    if state and state["kind"]=="low":
                        self._seen_low.add(key)
            # Первичный текст уже в SQLite, обработчик разбужен до подготовки медиа.
            if media and item is not None and not local:
                try:
                    db.media.feed(self.run_id,item,alerts)
                except Exception:
                    self.jobs.error.emit("Не удалось подготовить запись. Событие сохранено.")
            return result
        result = self._db(write)
        self.alarms=len(self._seen_falls)
        self.low_warnings=len(self._seen_low)
        return result

    def _show(self, item, events, discontinuity=False):
        actions = self._record(events,item,discontinuity)
        if actions:
            self.store_progress()
        if self.first is None:
            self.first = item.ms
        self.current_ms = item.ms
        self.index = getattr(item, "index", self.n)
        if not self.file:
            self.recent.append((item.ms,item.pose is not None))
            while self.recent and item.ms-self.recent[0][0]>5000:self.recent.popleft()
            self.recent_n=len(self.recent)
            self.recent_known=sum(int(known) for _,known in self.recent)
        packet = SimpleNamespace(item=item, actions=actions, index=self.index,
                                 duration=self.duration, total=self.total,
                                 n=self.n, known=self.known, fps=self.fps,
                                 recent_n=self.recent_n,recent_known=self.recent_known,
                                 jump=discontinuity)
        while not self.stop.is_set():
            if self.free.acquire(timeout=.1):
                self.jobs.frame.emit(self, packet)
                return

    def _run(self):
        error = ""
        try:
            # Один снимок настроек на сеанс. Время в интерфейсе не участвует в детекторе.
            self.low_options = self._db(lambda db:dict(db.low_options()))
            self.health.low_options = dict(self.low_options)
            if self.file:
                self._play()
            else:
                self._stream()
        except Exception as exc:
            if not self.stop.is_set():
                error = explanation(exc)
        finally:
            try:
                self._end_media("Наблюдение прервано" if error else "Источник остановлен")
                self._save()
            except Exception as exc:
                error = explanation(exc)
            self.jobs.ended.emit(self, error)

    def _pace(self, ms, jump=False):
        # Привязка только к времени источника. За время ожидания можно отменить показ или сменить позицию.
        if self.check or self.camera or jump or self.due is None:
            self.due = time.monotonic()
            return
        self.due = max(time.monotonic()-.2, self.due + max(0, ms-self.current_ms)/1000/self.speed)
        while not self.stop.is_set() and self.commands.empty():
            if self.paused:
                self.stop.wait(.025)
                self.due = time.monotonic()
                continue
            remaining = self.due - time.monotonic()
            if remaining <= 0:
                return
            self.stop.wait(min(.02, remaining))

    def _stream(self):
        from live_control import supervised
        from pipeline import demo
        self._begin()
        if self.stop.is_set() or self.run_id is None:
            if self.camera:self.health.stop()
            return
        source = supervised(self.source,self.stop,self.health,device_id=self.device_id,
                   auto=self.auto_reconnect,on_gap=lambda:self._end_media("Наблюдение прервано")) if self.camera else demo()
        start = time.monotonic()
        with closing(source):
            for item in source:
                self._pace(item.ms)
                if self.stop.is_set():
                    break
                self.n += 1
                self.known += item.pose is not None
                self.fps = self.n/max(.01,time.monotonic()-start)
                self.max_ms = item.ms
                self._show(item, [item] if item.event else [])
        if not self.stop.is_set() and (self.camera or not self.n):
            raise RuntimeError("Поток остановлен. Уточните доступ к устройству и подключитесь снова.")

    def _play(self):
        from playback import Playback
        with Playback(self.source, stop=self.stop, low_options=self.low_options) as p:
            self.duration, self.total = p.duration_ms, p.total_frames
            self._begin(p.media_id)
            if self.stop.is_set() or self.run_id is None:return
            last_save = time.monotonic()
            while not self.stop.is_set():
                try:
                    op, arg = self.commands.get_nowait()
                except queue.Empty:
                    if self.paused or self.finished:
                        self.due = None
                        self.stop.wait(.018)
                        continue
                    op, arg = "play", 0
                jump = op != "play"
                if jump:
                    self.replaying=True
                    self._end_media("Переход по шкале времени")
                    self.jobs.progress.emit(self, "seek")
                    self.finished = False
                if op == "seek":
                    item = p.seek(arg)
                elif op == "step":
                    item = p.step(arg)
                elif op == "restart":
                    item = p.restart()
                else:
                    item = p.next_frame()
                events = p.pop_events()
                if self.stop.is_set():
                    break
                self.n, self.known, self.fps = p.measured, p.known, p.fps
                self.max_ms = p.processed_ms
                self.duration, self.total = p.duration_ms, p.total_frames
                if item is None:
                    self._record(events)
                    self._end_media("Конец записи")
                    if not self.n:
                        raise ValueError("Нет доступных кадров. Проверьте формат записи.")
                    self._save()
                    self.finished = self.paused = True
                    self.jobs.progress.emit(self, "eof")
                    if self.check:
                        break
                    continue
                self._pace(item.ms, jump)
                self.recent_n,self.recent_known=p.coverage(item.ms)
                if self.stop.is_set():
                    break
                self._show(item, events, jump)
                if time.monotonic()-last_save >= 8:
                    self._save()
                    last_save = time.monotonic()
