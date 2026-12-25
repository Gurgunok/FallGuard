"""Локальная запись происшествий. Поток журнала не кодирует видео и не выполняет HTTP."""
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
import errno
import os
import queue
import sqlite3
import threading
import time
import uuid

import incident_media_codec as codec
from incident_media_store import (
    ACTIVE, READY, STATUS, RETENTION, available, binding, cleanup, configure, db_path, delete,
    digest, expired, get, info, managed_path, migrate, playback_path, policy, revoke, setting,
    thumbnail, transaction, video_bytes, _RECORDERS,
)

PRE_MS, POST_MS = 5000, 10000
MIN_STEP_MS = 50
MAX_RING, MAX_FRAMES = 110, 320
MAX_CLIPS, MAX_PHOTOS = 3, 4
NO_TRIGGER = "Нет надёжного кадра в момент тревоги"
BUSY = "Очередь обработки заполнена"
STARTUP = "Запись прервана до завершения программы"
UNAVAILABLE = "Не удалось подготовить запись. Проверьте кодек и доступ к хранилищу"


@dataclass(slots=True)
class _Job:
    row: dict
    kind: str
    samples: list
    partial: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def key(self):
        return (self.row["incident_id"],self.kind)

    def abort(self, erase):
        self.cancel.set()
        if erase:
            for sample in tuple(self.samples):
                sample.clear()
        self.samples.clear()


def _connect(path):
    # Не создаём новую БД при перемещении или удалении работающего журнала.
    c=sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=2)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _public_error(exc):
    if isinstance(exc,OSError) and (exc.errno==errno.ENOSPC or getattr(exc,"winerror",None)==112):
        return "Не хватает места на диске"
    if isinstance(exc,ImportError):
        return "Не установлен кодек MP4"
    return UNAVAILABLE


class Recorder:
    """По одному экземпляру на журнал. feed/stop/close вызываются его владельцем."""
    def __init__(self,journal,*,startup=True,encoder=None,ready=None,failed=None):
        self.journal=journal
        self.c=journal.db
        self.path=db_path(self.c)
        self.simulation=bool(getattr(journal,"simulation",False))
        self._explicit=False
        self._lock=threading.Lock()
        self._encoder=encoder or codec.encode
        self._ready,self._failed=ready,failed
        self._closed=threading.Event()
        self._workers={}
        self._queues={"photo":queue.Queue(MAX_PHOTOS),"video":queue.Queue(MAX_CLIPS)}
        self._pending={}
        self._active={}
        self._ring=deque(maxlen=MAX_RING)
        self._run=self._last=self._shape=self._origin=None
        if startup and not self.simulation and self.path:
            self._recover()
        self._policy=policy(self.c)
        _RECORDERS[id(self.c)]=self
        if startup and not self.simulation and self.path:
            pending=self.c.execute("SELECT 1 FROM incident_media WHERE expires_at IS NOT NULL "
                                   "AND status IN ('ready','partial') LIMIT 1").fetchone()
            if pending:
                self._worker("video")

    def _recover(self):
        # Один основной экземпляр журнала. Только принадлежащие ему незавершённые работы.
        stale=self.c.execute("SELECT incident_id FROM incident_media "
                             "WHERE status IN ('collecting','encoding')").fetchall()
        with transaction(self.c):
            self.c.execute("UPDATE incident_media SET status='error',reason=?,video_revoked=1 "
                           "WHERE status IN ('collecting','encoding')",(STARTUP,))
            self.c.execute("UPDATE incident_media SET photo_status='cancelled',photo_revoked=1 "
                           "WHERE photo_status='pending'")
        if not policy(self.c)["private"]:
            configure(self.c,private=True)
        for (key,) in stale:
            row=get(self.c,key)
            for shadow in (False,True):
                try:
                    managed_path(self.c,row,shadow=shadow,temp=True).unlink(missing_ok=True)
                    # Возможный обрыв между атомарным os.replace и COMMIT SQLite.
                    # Удаляем только файл с заранее сохранённой проверенной подписью.
                    partial=managed_path(self.c,row,shadow=shadow)
                    sealed=row["shadow_sha256" if shadow else "file_sha256"]
                    if sealed and not row["relative_path"] and partial.is_file() and digest(partial)==sealed:
                        partial.unlink()
                except (OSError,ValueError):
                    pass
        cleanup(self.c)

    def _worker(self,kind):
        if kind in self._workers and self._workers[kind].is_alive():
            return
        worker=threading.Thread(target=self._serve,args=(kind,),daemon=True,
                                name="Снимки происшествий" if kind=="photo" else "Фрагменты происшествий")
        self._workers[kind]=worker
        worker.start()

    def _all(self):
        with self._lock:
            return list(self._pending.values())

    def _reserve(self,job):
        with self._lock:
            limit=MAX_CLIPS if job.kind=="video" else MAX_PHOTOS
            if job.key in self._pending or sum(k==job.kind for _,k in self._pending)>=limit:
                return False
            self._pending[job.key]=job
            return True

    def _forget(self,job):
        with self._lock:
            self._pending.pop(job.key,None)
        job.samples.clear()

    def changed(self,new,local_changed,cancel_photo):
        self._explicit=True
        self._policy=dict(new)
        if local_changed:
            for entry in self._ring:
                entry.clear()
            self._ring.clear()
            self._active.clear()
        for job in self._all():
            if (job.kind=="photo" and cancel_photo) or (job.kind=="video" and local_changed):
                job.abort(erase=True)
                if job.kind=="video":
                    self._active.pop(job.key[0],None)
        # Удаляем из учёта сбор, который ещё не попадал в поток кодирования.
        for job in self._all():
            if job.cancel.is_set() and job.kind=="video" and job.row["status"]=="collecting":
                self._forget(job)
        if new["retention"] and self.path and not self.simulation and not self._closed.is_set():
            self._worker("video")

    def cancel(self,key):
        active=self._active.pop(key,None)
        for job in self._all():
            if job.key[0]==key:
                # У пересекающихся событий могут быть общие кадры. Здесь отзывается
                # только один фрагмент, их обнуление требуется при смене политики.
                job.abort(erase=job.kind=="photo")
                if job is active:
                    self._forget(job)

    def cancel_remote(self,generation):
        for job in self._all():
            if job.kind=="photo" and job.row["generation"]==generation:
                job.abort(erase=True)

    def _emit(self,job,success,payload=None):
        r=job.row
        if not r["generation"] or r[job.kind+"_content"]=="off" or job.cancel.is_set():
            return
        try:
            callback=self._ready if success else self._failed
            if callback is None:
                import notify
                callback=notify.media_ready if success else notify.media_failed
            callback(self.path,r["incident_id"],r["run_id"],r["generation"],job.kind,payload)
        except Exception:
            # Успешная локальная запись не зависит от транспорта.
            pass

    def _submit(self,job):
        try:
            self._worker(job.kind)
            self._queues[job.kind].put_nowait(job)
        except (queue.Full,RuntimeError):
            self._failure(self.c,job,BUSY)
            self._emit(job,False,BUSY)
            self._forget(job)

    def _failure(self,c,job,reason):
        key,kind=job.key
        with transaction(c):
            if kind=="video":
                c.execute("""UPDATE incident_media SET status='error',reason=?
                             WHERE incident_id=? AND status IN ('collecting','encoding')""",(reason,key))
            else:
                c.execute("""UPDATE incident_media SET photo_status='error',photo_reason=?
                             WHERE incident_id=? AND photo_status='pending'""",(reason,key))

    def _serve(self,kind):
        work=self._queues[kind]
        maintenance=time.monotonic()+60
        while not self._closed.is_set() or not work.empty():
            try:
                job=work.get(timeout=.08)
            except queue.Empty:
                if kind=="video" and not self.simulation and time.monotonic()>=maintenance:
                    maintenance=time.monotonic()+60
                    try:
                        with closing(_connect(self.path)) as c:
                            cleanup(c)
                    except (OSError,sqlite3.Error):
                        pass
                continue
            try:
                codec.allowed(job.cancel)
                with closing(_connect(self.path)) as c:
                    try:
                        if kind=="photo":
                            self._encode_photo(c,job)
                        else:
                            self._encode_clip(c,job)
                    except codec.Cancelled:
                        raise
                    except Exception as exc:
                        reason=_public_error(exc)
                        self._failure(c,job,reason)
                        self._emit(job,False,reason)
            except (codec.Cancelled,OSError,sqlite3.Error):
                pass
            finally:
                self._forget(job)
                work.task_done()

    def _encode_photo(self,c,job):
        r=job.row
        reason=""
        if not job.samples:
            reason=NO_TRIGGER
        else:
            codec.allowed(job.cancel)
            s=job.samples[0]
            if s.ms!=r["t0_ms"] or (r["photo_content"]=="skeleton" and not s.points):
                reason=NO_TRIGGER
        if reason:
            self._failure(c,job,reason)
            self._emit(job,False,reason)
            return
        with transaction(c):
            live=get(c,r["incident_id"])
            if (not live or live["photo_revoked"] or live["photo_status"]!="pending"
                or not binding(c,r["incident_id"],r["run_id"],r["generation"])):
                c.execute("UPDATE incident_media SET photo_status='cancelled',photo_revoked=1 "
                          "WHERE incident_id=?",(r["incident_id"],))
                return
        image=codec.jpeg(s.draw(r["photo_content"]))
        codec.allowed(job.cancel)
        with transaction(c):
            c.execute("UPDATE incident_media SET photo_status='ready' WHERE incident_id=? "
                      "AND photo_status='pending' AND photo_revoked=0",(r["incident_id"],))
            if not available(c,r["incident_id"],r["run_id"],r["generation"],"photo"):
                c.execute("UPDATE incident_media SET photo_status='cancelled',photo_revoked=1 "
                          "WHERE incident_id=?",(r["incident_id"],))
                return
        self._emit(job,True,image)

    def _encode_clip(self,c,job):
        r=job.row
        key=r["incident_id"]
        if len(job.samples)<2:
            reason=NO_TRIGGER if not job.samples else "Недостаточно кадров для видео"
            self._failure(c,job,reason)
            self._emit(job,False,reason)
            return
        start,end=job.samples[0].ms,job.samples[-1].ms
        if not start<=r["t0_ms"]<=end:
            self._failure(c,job,NO_TRIGGER)
            self._emit(job,False,NO_TRIGGER)
            return
        def verify():
            codec.allowed(job.cancel)
            current=get(c,key)
            if (not current or current["status"]!="encoding" or current["storage_key"]!=r["storage_key"]
                or expired(current) or policy(c)["local"]!=r["content"]):
                raise codec.Cancelled()
            return current
        staged=[]
        committed=[]
        shadow_error=False
        try:
            current=verify()
            shadow=(r["content"]=="original" and r["video_content"]=="skeleton"
                    and not current["video_revoked"])
            for safe in ([False,True] if shadow else [False]):
                path=managed_path(c,r,shadow=safe,temp=True,create=True)
                target=managed_path(c,r,shadow=safe)
                if path.exists() or target.exists():
                    raise ValueError("Путь уже занят")
                part=[path,target,None]
                staged.append(part)
                try:
                    self._encoder(path,job.samples,"skeleton" if safe else r["content"],job.cancel)
                    codec.allowed(job.cancel)
                    part[2]=digest(path)
                except codec.Cancelled:
                    raise
                except Exception:
                    if not safe:
                        raise
                    shadow_error=True
            # Статус остаётся encoding. Эти контрольные суммы позволят убрать
            # только собственные файлы после обрыва между переименованием и COMMIT.
            with transaction(c):
                verify()
                c.execute("UPDATE incident_media SET file_sha256=?,shadow_sha256=? "
                          "WHERE incident_id=? AND status='encoding'",
                          (staged[0][2],(staged[1][2] or "") if len(staged)>1 else "",key))
            with transaction(c):
                current=verify()
                for i,(path,target,signature) in enumerate(staged):
                    if not signature or (i>0 and current["video_revoked"]):
                        continue
                    if managed_path(c,r,shadow=bool(i))!=target or target.exists():
                        raise ValueError("Изменился каталог")
                    codec.allowed(job.cancel)
                    os.replace(path,target)
                    committed.append((target.name,signature))
                status="partial" if job.partial else "ready"
                private_ref=committed[1] if len(committed)>1 else ("","")
                c.execute("""UPDATE incident_media SET status=?,reason=?,relative_path=?,file_sha256=?,
                             shadow_path=?,shadow_sha256=?,first_ms=?,last_ms=?,duration_ms=?,trigger_ms=?,
                             frame_count=? WHERE incident_id=? AND status='encoding'""",
                          (status,job.partial,*committed[0],*private_ref,start,end,end-start,
                           r["t0_ms"]-start,len(job.samples),key))
            committed.clear()
        finally:
            for path,target,signature in staged:
                try:
                    path.unlink(missing_ok=True)
                    if (target.name,signature) in committed and target.is_file() and digest(target)==signature:
                        target.unlink()
                except OSError:
                    pass
        if r["video_content"]!="off":
            ok=not shadow_error and available(c,key,r["run_id"],r["generation"],"video")
            self._emit(job,ok,None if ok else "Видео недоступно для отправки")

    def _begin(self,key,t0,item,p):
        if get(self.c,key):
            return
        row=self.c.execute("SELECT run_id,first_ms FROM incidents WHERE id=?",(key,)).fetchone()
        if not row or tuple(row)!=(self._run,t0):
            return
        generation=setting(self.c,"generation")
        if self.simulation or not binding(self.c,key,self._run,generation):
            generation=""
        photo=p["remote"] if generation and p["photo"] else "off"
        local=p["local"]
        video=p["video"] if generation and local!="off" else "off"
        remote=("original" if local==p["remote"]=="original" else "skeleton") if video!="off" else "off"
        if local==photo=="off":
            return
        status="off" if local=="off" else "collecting"
        reason=""
        if not self.path:
            status="error"
            reason="Временная база не сохраняет материалы"
            photo=remote=video="off"
        created=time.time()
        expiry=created+p["retention"]*86400 if p["retention"] and local!="off" else None
        with transaction(self.c):
            cur=self.c.execute("""INSERT OR IGNORE INTO incident_media
                  (incident_id,run_id,generation,t0_ms,created_at,expires_at,storage_key,
                   status,content,reason,photo_content,photo_status,video_content,video_mode)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (key,self._run,generation,t0,created,expiry,uuid.uuid4().hex,status,local,reason,
                   photo,"pending" if photo!="off" else "off",remote,video))
        if not cur.rowcount or not self.path:
            return
        record=get(self.c,key)
        if photo!="off":
            # У снимка своя копия. Отзыв отправки не портит локальный фрагмент.
            trigger=codec.sample(item,original=photo=="original") if t0==int(item.ms) else None
            if trigger is None:
                exact=next((x for x in self._ring if x.ms==t0),None)
                if exact and (photo=="skeleton" or exact.pixels is not None):
                    trigger=codec.Sample(t0,exact.width,exact.height,exact.points,
                                         exact.pixels.copy() if photo=="original" else None)
            snap=_Job(record.copy(),"photo",[trigger] if trigger is not None else [])
            if self._reserve(snap):
                self._submit(snap)
            else:
                self._failure(self.c,snap,BUSY)
                self._emit(snap,False,BUSY)
        if local=="off":
            return
        samples=[s for s in self._ring if t0-PRE_MS<=s.ms<=t0+POST_MS]
        job=_Job(record,"video",samples)
        if not self._reserve(job):
            self._failure(self.c,job,BUSY)
            self._emit(job,False,BUSY)
            return
        if (not samples or min(abs(s.ms-t0) for s in samples)>120 or
                (local=="skeleton" and not any(s.points and abs(s.ms-t0)<=120 for s in samples))):
            job.samples.clear()
            job.partial=NO_TRIGGER
            self._submit(job)
            return
        tolerance=min(250,max(MIN_STEP_MS,samples[1].ms-samples[0].ms)) if len(samples)>1 else 0
        if t0<PRE_MS or t0-samples[0].ms<PRE_MS-tolerance:
            job.partial="Короткая предыстория"
        if not any(s.ms==t0 for s in samples):
            job.partial="В кадрах есть пропуск у момента тревоги"
        self._active[key]=job

    def _finish(self,key,reason=""):
        job=self._active.pop(key,None)
        if job is None or job.cancel.is_set():
            return
        if reason:
            job.partial=" · ".join(filter(None,(job.partial,reason)))
        with transaction(self.c):
            updated=self.c.execute("UPDATE incident_media SET status='encoding' "
                                   "WHERE incident_id=? AND status='collecting'",(key,))
        if not updated.rowcount:
            self._forget(job)
            return
        job.row["status"]="encoding"
        self._submit(job)

    def feed(self,run_id,item,alerts=(),discontinuity=False):
        """После фиксации текста, ровно для текущего кадра, без обратного заполнения при поиске."""
        if self._closed.is_set():
            return
        p=policy(self.c)
        if p!=self._policy:
            self.changed(p,p["local"]!=self._policy["local"],p["remote"]!=self._policy["remote"]
                         or p["photo"]!=self._policy["photo"])
        if self.simulation and not self._explicit:
            return
        if p["local"]=="off" and not (alerts and p["photo"]):
            return
        if ((getattr(item,"tracking_lost",False)
             and getattr(item,"posture","")=="Отслеживание потеряно")
                or getattr(item,"tracking","")=="повторный захват"):
            # На границе субъекта текущий кадр не принадлежит подтверждённой
            # траектории. Его нельзя сохранять даже при разрешённом исходном видео.
            self.stop(reason="Утрачена непрерывность отслеживания")
            return
        now=int(item.ms)
        if self._run!=run_id:
            self.stop(self._run,"Источник изменён")
            origin=self.c.execute("SELECT origin FROM runs WHERE id=?",(run_id,)).fetchone()
            if not origin or origin[0] not in ("camera","upload","demo","test"):
                return
            self._run,self._origin=run_id,origin[0]
        if discontinuity or (self._last is not None and now<self._last):
            self.stop(run_id,"Переход по шкале времени")
            return
        if self._last==now and not alerts:
            return
        self._last=now
        frame=None
        if p["local"]!="off":
            while self._ring and self._ring[0].ms<now-PRE_MS:
                self._ring.popleft()
            take=(not self._ring or now-self._ring[-1].ms>=MIN_STEP_MS
                  or bool(alerts) or any(now==j.row["t0_ms"]+POST_MS for j in self._active.values()))
            if take and (not self._ring or self._ring[-1].ms!=now):
                frame=codec.sample(item,original=p["local"]=="original")
                if frame is not None:
                    shape=(frame.width,frame.height)
                    if self._shape is not None and self._shape!=shape:
                        for k in list(self._active):
                            self._finish(k,"Размер изображения изменён")
                        self._ring.clear()
                    self._shape=shape
                    self._ring.append(frame)
            for k,job in list(self._active.items()):
                end=job.row["t0_ms"]+POST_MS
                if frame and now<=end:
                    job.samples.append(frame)
                if now>=end:
                    gap=min(250,max(MIN_STEP_MS,job.samples[-1].ms-job.samples[-2].ms)) if len(job.samples)>1 else 0
                    self._finish(k,"" if job.samples and end-job.samples[-1].ms<=gap else "Пропуск в конце записи")
                elif len(job.samples)>=MAX_FRAMES:
                    self._finish(k,"Достигнут предел размера буфера")
        for key,t0 in alerts:
            if key is not None:
                self._begin(int(key),int(t0),item,p)

    def stop(self,run_id=None,reason="Источник остановлен"):
        if run_id is not None and self._run!=run_id:
            return
        for key in list(self._active):
            self._finish(key,reason)
        self._ring.clear()
        self._run=self._last=self._shape=self._origin=None

    def wait(self,timeout=5):
        deadline=time.monotonic()+timeout
        while any(q.unfinished_tasks for q in self._queues.values()):
            if time.monotonic()>=deadline:
                return False
            time.sleep(.005)
        return True

    def close(self,timeout=3):
        if self._closed.is_set():
            return
        self.stop()
        self._closed.set()
        deadline=time.monotonic()+timeout
        for t in self._workers.values():
            t.join(max(0,deadline-time.monotonic()))
        for job in self._all():
            job.abort(erase=True)
            self._failure(self.c,job,"Программа закрыта до завершения обработки")
        if _RECORDERS.get(id(self.c)) is self:
            _RECORDERS.pop(id(self.c),None)
