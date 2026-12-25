"""Проверки согласованности наблюдений поверх неизменённых модели и правил V4."""
from collections import deque
from dataclasses import dataclass
import math
import numpy as np
from motion import measure, NAMES
from observation_states import Tracker
from posture import LowEpisodes, Warning
from geometry_guard import reliable

CORE=(11,12,23,24)
BONES=((11,13),(13,15),(12,14),(14,16),(23,25),(25,27),(24,26),(26,28))
LIMIT=260
GAP=5_000


@dataclass
class Body:
    t:int
    points:object
    x:float
    y:float
    length:float
    angle:float
    box:tuple
    sy:float
    hy:float


def body(t,a):
    sample=measure(t,a)
    if sample is None:return None
    p=sample.pose
    pts=a[list(CORE),:2]
    l=p.length
    padding=l*.38
    box=(*map(float,pts.min(axis=0)-padding),*map(float,pts.max(axis=0)+padding))
    return Body(t,a,(p.sx+p.hx)/2,(p.sy+p.hy)/2,l,p.angle,box,p.sy,p.hy)


def overlap(a,b):
    x,y,r,d=a
    u,v,z,w=b
    area=max(0,min(r,z)-max(x,u))*max(0,min(d,w)-max(y,v))
    return area/max(1,min((r-x)*(d-y),(z-u)*(w-v)))


def unusual(old,new):
    l=max(old.length,new.length)
    dx,dy=(new.x-old.x)/l,(new.y-old.y)/l
    dt=min(.30,max(.01,(new.t-old.t)/1000))
    angular=abs(new.angle-old.angle)
    ratio=new.length/old.length
    iou=overlap(old.box,new.box)
    # Значительное движение вниз допустимо, если перемещение торса согласовано.
    down=dy>.08 and abs(dx)<1.25 and dy<1.6+dt*5
    bad=0
    for i,j in BONES:
        a,b=old.points,new.points
        if min(a[i,2],a[j,2],b[i,2],b[j,2])<.55:continue
        u,v=np.linalg.norm(a[i,:2]-a[j,:2]),np.linalg.norm(b[i,:2]-b[j,:2])
        if max(u,v)>.45*l and min(u,v)<.26*max(u,v):bad+=1
    if not .32<=ratio<=3.1 or (not down and not .46<=ratio<=2.2):
        return 'резкая смена масштаба'
    if (iou<.04 and math.hypot(dx,dy)>.95+2.2*dt and not down) or abs(dx)>1.65+2*dt:
        return 'пространственный скачок'
    if not down and ((angular>102 and dt<.20) or (bad>=3 and (iou<.35 or angular>52))):
        return 'несогласованная геометрия'
    return ''


class Continuity:
    def __init__(self):
        self.last=None
        self.candidate=None
        self.hits=0
        self.waiting=False
        self.corroborated=False
        self.reason=''
        self.rebound=False
        self.gaps=0
        self.missing=0
        self.since=0
        self.change=False
        self.uncertain=False

    def check(self,t,a,other=None):
        self.change=self.rebound=False
        b=body(t,a)
        self.since=t-self.last.t if self.last else 0
        if b is None:
            self.missing+=1
            if self.missing==1:self.gaps+=1
            self.candidate=None
            self.hits=0
            self.reason='недостаточно опорных точек'
            return None
        suspect=unusual(self.last,b) if self.last else ''
        if self.since>LIMIT or suspect or self.waiting:
            if not self.waiting:
                self.corroborated=False
                self.reason=suspect or 'перерыв наблюдения'
            self.waiting=True
            self.uncertain=True
            if not self.candidate or unusual(self.candidate,b):
                self.corroborated=False
                self.hits=0
            self.candidate=b
            self.hits+=1
            if other is not None:
                corroboration=body(t,other)
                if corroboration is not None:
                    self.corroborated=(overlap(b.box,corroboration.box)>.16 and
                        .38<=corroboration.length/b.length<=2.6)
            # Нельзя отличить повторяющийся ложный объект от человека по одной уверенности.
            # При скачке за пределы прошлой области нужна вторая независимая оценка.
            same=bool(self.last and overlap(self.last.box,b.box)>.18 and not suspect)
            if self.hits<3 or not (self.corroborated or same):
                self.reason=('проверка повторного захвата' if same or self.corroborated
                             else 'после разрыва не подтверждено совпадение областей')
                self.missing+=1
                return None
            self.change=not same
            self.rebound=True
            self.waiting=self.uncertain=False
            self.hits=0
            self.candidate=None
        self.reason=''
        self.missing=0
        self.last=b
        return b


class Observations:
    def __init__(self,mode='v2',threshold=.97,*,low_options=None,defer_low=False):
        self.hysteresis=Warning()
        self.low=None if defer_low else LowEpisodes(low_options)
        self.tracker=Tracker(mode)
        self.mode=mode
        self.threshold=threshold
        self.continuity=Continuity()
        self.valid=deque(maxlen=32)
        self.buffer=deque(maxlen=80)
        self.smooth_count=0
        self.last_t=None
        self.max_gap=0

    @property
    def active(self):
        return self.tracker.active

    def step(self,t,a,*,extra=False,score=None,other=None,eligible=False):
        if self.last_t is not None and t<=self.last_t:raise ValueError('Метки времени должны возрастать.')
        dt=0 if self.last_t is None else t-self.last_t
        self.last_t=t
        c=self.continuity
        # Доверенный трек использует прежний контроль движения. Длина
        # проекции при движении к камере сама по себе ненадёжна.
        history=self.tracker.base.extractor.history
        tracked=bool(c.last and not c.waiting and 0<t-c.last.t<=LIMIT and
                     sum(not sample.filled for sample in history)>=3)
        if tracked:
            candidate=body(t,a)
            tracked=candidate is not None and not unusual(c.last,candidate)
        a,rejection,hidden=reliable(a,acquiring=not tracked)
        # Мгновенный взлёт плеч из устойчивой низкой позы создаёт ложную
        # опору для расчёта следующего спуска. Исключается только выброс вверх.
        if (not rejection and c.last and c.last.angle>=70
                and 0<t-c.last.t<=120 and len(self.valid)>=3 and all(b.angle>=60 for b in list(self.valid)[-3:])):
            candidate=body(t,a)
            if (candidate and c.last.angle-candidate.angle>42 and
                    c.last.sy-candidate.sy>1.15*c.last.length):
                a=np.zeros_like(a)
                rejection='резкий выброс опорных точек вверх'
                hidden=tuple(range(33))
        b=c.check(t,a,other)
        if rejection:
            c.reason=rejection
            self.tracker.base.extractor.history.clear()
            self.tracker.rolling.clear()
        if c.rebound:
            # Новый объект не должен закрыть предыдущий инцидент. Номер продолжается.
            if c.change:
                n=self.tracker.base.number
                self.tracker=Tracker(self.mode)
                self.tracker.base.number=n
            else:
                self.tracker.base.extractor.history.clear()
                self.tracker.base.rising=self.tracker.base.anchor=None
                self.tracker.rolling.clear()
            self.valid.clear()
        if b is None:self.valid.clear()
        while self.valid and t-self.valid[0].t>850:self.valid.popleft()
        motion=False
        delta_shoulder=delta_hip=0.
        if b:
            # Движения рук не заменяют смещение двух центров корпуса.
            for prev in self.valid:
                if t-prev.t<100:continue
                sd=(b.sy-prev.sy)/prev.length
                hd=(b.hy-prev.hy)/prev.length
                if sd+hd>delta_hip+delta_shoulder:delta_shoulder,delta_hip=sd,hd
                if sd>=.16 and hd>=.08 and (b.angle>=24 or b.angle-prev.angle>=12 or hd>=.45):
                    motion=True
                    delta_shoulder,delta_hip=sd,hd
                    break
            self.valid.append(b)
        r=self.tracker.step(t,a if b else np.zeros_like(a),bool(motion and extra))
        r.tracking_lost=bool(not b and (c.waiting or c.last is not None))
        r.trusted=b is not None
        r.tracking=c.reason or ('повторный захват' if c.rebound else 'согласовано')
        if r.tracking_lost and c.waiting:
            r.posture=r.state='Отслеживание потеряно'
            r.phase='unknown'
        if rejection:
            r.posture=r.state='Недостаточно данных'
            r.phase='unknown'
        r.identity_changed=c.change
        r.hidden_joints=hidden
        r.fall_pending=self.active
        self.hysteresis.apply(r)
        if self.low is not None:self.low.apply(r)
        if r.event=='recovered':self.valid.clear()
        r.features.update(quality=r.quality,dt_ms=dt,missing_ms=c.since if c.missing or c.rebound else 0,
                          gaps=c.gaps,tracked=int(r.trusted),motion_gate=int(motion),
                          window_hip=delta_hip,window_shoulder=delta_shoulder,
                          temporal_score=score,temporal_threshold=self.threshold)
        self.buffer.append(dict(t=int(t),angle=r.angle,q=r.quality,phase=r.phase,
                                status=r.tracking,interval=dt,drop=r.drop,velocity=r.speed))
        while self.buffer and t-self.buffer[0]['t']>GAP:self.buffer.popleft()
        r.diagnostic=None
        if r.event=='alert':
            vector={k:float(v) for k,v in zip(NAMES,r.vector)} if r.vector is not None else {}
            r.diagnostic={'version':'4.3','ms':int(t),'method':r.signal_method,
               'angle':r.angle,'quality':r.quality,'gap_count':c.gaps,'history':list(self.buffer),
               'tracking':r.tracking,'core':vector,'confidence_min':float(min(a[list(CORE),2])),
               'score':score,'threshold':self.threshold,'eligible':bool(eligible),'motion':motion,
               'window_shoulder':delta_shoulder,'window_hip':delta_hip}
        return r



