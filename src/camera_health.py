"""Состояние локального захвата. Движение человека, наличие позы и свежесть кадра независимы."""
import os
from datetime import datetime
import threading
import time

_LOCK=threading.RLock()
_RUNNING={}


def _key(c):
    name=c.execute('PRAGMA database_list').fetchone()[2]
    return os.path.normcase(os.path.abspath(name)) if name else ('memory',id(c))


def runtime_status(c):
    with _LOCK:
        h=_RUNNING.get(_key(c))
    return h.snapshot() if h else dict(state='stopped',age=None,run_id=None,camera_id=None,
                                      updated=None,timeout=5.)


def register(c,h,run):
    h.run_id=run
    h.camera_id=c.execute('SELECT camera_id FROM runs WHERE id=?',(run,)).fetchone()[0]
    h.key=_key(c)
    with _LOCK:_RUNNING[h.key]=h


def unregister(h):
    with _LOCK:
        if _RUNNING.get(h.key) is h:_RUNNING.pop(h.key,None)


class Health:
    """Обрыв начинается после тайм-аута, возвращение требует трёх кадров и 0,35 с."""
    def __init__(self,timeout=5.,clock=time.monotonic,on_change=None):
        self.lock=threading.RLock()
        self.timeout=float(timeout)
        self.clock=clock
        self.on_change=on_change
        self.key=self.run_id=self.camera_id=None
        self.state='stopped'
        self.last=self.begin=self.stable=self.outage_since=None
        self.count=0
        self.updated=None
        self.reset_at=None
        self.cancelled=False

    @property
    def age(self):
        return None if self.last is None else max(0.,self.clock()-self.last)

    def snapshot(self):
        with self.lock:
            state=self.state
            age=self.age
            if state=='live' and age is not None and age>=min(1.,.4*self.timeout):
                state='disconnected' if age>=self.timeout else 'gap'
            return dict(state=state,age=age,run_id=self.run_id,camera_id=self.camera_id,
                        updated=self.updated,timeout=self.timeout)

    def _set(self,state,event='',duration=0.):
        if self.state==state and not event:return
        self.state=state
        if self.on_change:self.on_change(state,event,duration)

    def start(self):
        with self.lock:
            self.begin=self.clock()
            self.last=self.stable=self.outage_since=None
            self.count=0
            self.cancelled=False
            self.updated=None
            self._set('connecting')

    def temporary(self):
        with self.lock:
            if self.cancelled:return
            self.stable=None
            self.count=0
            if self.outage_since is None:self._set('gap')

    def tick(self):
        with self.lock:
            if self.cancelled or self.state=='stopped':return
            now=self.clock()
            start=self.last if self.last is not None else self.begin
            if now-start>=self.timeout and self.outage_since is None:
                self.stable=None
                self.count=0
                self.outage_since=start
                self._set('disconnected','open',now-start)
            elif now-start>=min(1.,.40*self.timeout) and self.state=='live':
                self.temporary()

    def retry(self):
        with self.lock:
            if not self.cancelled:
                self.count=0
                self.stable=None
                self._set('reconnecting')

    def failed(self):
        with self.lock:
            if not self.cancelled:self._set('disconnected')

    def frame(self):
        with self.lock:
            if self.cancelled or self.state=='stopped':return
            self.tick()
            now=self.clock()
            if self.last is None or now-self.last>min(1.,.4*self.timeout):
                self.stable=None
                self.count=0
            self.last=now
            self.updated=datetime.now().astimezone().isoformat(timespec='seconds')
            if self.outage_since is None:
                self._set('live')
                return
            if self.stable is None:self.stable=now
            self.count+=1
            if self.count>=3 and now-self.stable>=.35:
                elapsed=now-self.outage_since
                self.outage_since=None
                self._set('live','restored',elapsed)
            else:self._set('reconnecting')

    def stop(self):
        with self.lock:
            if self.cancelled:return
            self.cancelled=True
            elapsed=0. if self.outage_since is None else self.clock()-self.outage_since
            self._set('stopped','stopped' if self.outage_since is not None else '',elapsed)
            self.outage_since=None
            self.last=None
            self.updated=None
        unregister(self)


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS outages(
        id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id),
        started TEXT NOT NULL, ended TEXT, duration_s REAL NOT NULL DEFAULT 0,
        reason TEXT NOT NULL, resolution TEXT NOT NULL DEFAULT 'open'
        CHECK(resolution IN ('open','stopped','restored')))""")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_outage_per_run
        ON outages(run_id) WHERE resolution='open'""")


def outage_event(journal,run,event,seconds):
    from datetime import timedelta
    from notify import outage
    c=journal.db
    now=datetime.now().astimezone()
    iso=lambda d:d.isoformat(timespec='seconds')
    with c:
        c.execute('BEGIN IMMEDIATE')
        if event=='open':
            cur=c.execute("""INSERT OR IGNORE INTO outages(run_id,started,duration_s,reason)
                          VALUES(?,?,?,'Нет свежих кадров')""",(run,iso(now-timedelta(seconds=seconds)),seconds))
            if not cur.rowcount:return
            key=cur.lastrowid
        else:
            row=c.execute("SELECT id FROM outages WHERE run_id=? AND resolution='open'",(run,)).fetchone()
            if not row:return
            key=row[0]
            c.execute('UPDATE outages SET resolution=?,ended=?,duration_s=? WHERE id=?',
                      (event,iso(now),seconds,key))
    if event in ('open','restored'):
        outage(journal,key,run,restored=event=='restored',duration_s=seconds)
    return key

