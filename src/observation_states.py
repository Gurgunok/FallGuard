"""Слой наблюдения V4. Положение человека и события детектора имеют разные шкалы."""
from collections import deque
import math
import numpy as np
from motion import DetectorV2, NAMES
from posture import is_low

PHASES={'normal':'Обычная активность','warning':'Движение требует внимания',
        'low':'Низкая поза','prolonged':'Длительная низкая поза',
        'fall':'Возможное падение','inactive':'Нет движения',
        'recovery':'Возможное восстановление','outside':'Человек не виден',
        'unknown':'Недостаточно данных'}


class Tracker:
    """Событие запускается на текущей метке. Статический наклон самостоятельной тревоги не даёт."""
    def __init__(self,mode='v2',policy=None):
        self.base=DetectorV2(policy)
        self.mode=mode
        self.visible_at=None
        self.low_since=None
        self.prev=None
        self.rolling=deque()
        self.stood=False

    @property
    def active(self):
        return self.base.active

    def step(self,t,a,external=False):
        if self.prev is not None and t-self.prev>260:
            self.rolling.clear()
            self.low_since=None
        self.prev=t
        r=self.base.step(t,a)
        p=r.pose
        r.features=dict(zip(NAMES,map(float,r.vector))) if r.vector is not None else {}
        r.features.update(min_core=float(a[[11,12,23,24],2].min()))
        r.frame_features=r.features
        r.signal_method='V2' if r.event=='alert' else ''
        r.phase='unknown'
        if p is None:
            self.low_since=None
            self.rolling.clear()
            if self.visible_at is not None and t-self.visible_at>=700 and not np.any(a[:,2]>=.25):
                r.phase='outside'
                r.posture='Человек не виден'
            else:
                r.posture='Недостаточно данных'
            r.state=r.posture
            return r
        self.visible_at=t
        while self.rolling and t-self.rolling[0][0]>2750:
            self.rolling.popleft()
        self.rolling.append((t,p,r.quality))
        if p.angle<28:self.stood=True
        # Альтернативное правило для постепенного опускания и начала при наклонённом корпусе.
        # Используется лишь при выборе этого варианта на валидации.
        candidates=[]
        for u,q,conf in self.rolling:
            if not 280<=t-u<=2750 or min(conf,r.quality)<.40:
                continue
            L=q.length
            if not .40<=p.length/L<=1.95:
                continue
            dy=(p.hy-q.hy)/L
            sd=(p.sy-q.sy)/L
            da=p.angle-q.angle
            if p.angle>=54 and da>=25 and p.aspect>=1.12 and (p.aspect>=q.aspect*1.35 or p.angle>=74) and sd>=.65 and dy>=.21:
                candidates.append((sd+dy,q))
        recovered=r.event=='recovered'
        if recovered:self.rolling.clear()
        if not recovered and not self.active and (external or (self.mode=='adaptive' and candidates)):
            self.base.before=max(candidates,key=lambda x:x[0])[1] if candidates else self.rolling[0][1]
            self.base.anchor=None
            self.base.rising=None
            self.base.inactive=False
            self.base.number+=1
            r.incident=self.base.number
            r.state='Возможное падение'
            r.event='alert'
            r.signal_method='temporal' if external else 'adaptive'
        # Отдельная шкала позы без определения намерения и высоты реального пола.
        low=is_low(p)
        r.features.update(torso_deg=p.angle,aspect_current=p.aspect,low=int(low))
        if low:
            if self.low_since is None:self.low_since=t
            prolonged=t-self.low_since>=2000
            r.posture='Длительная низкая поза' if prolonged else 'Низкая поза'
            r.phase='prolonged' if prolonged else 'low'
            r.features['low_ms']=t-self.low_since
        else:
            self.low_since=None
            r.posture='Корпус вертикален' if p.angle<28 else 'Наклон корпуса'
            r.phase='warning' if p.angle>=35 and (r.drop or 0)>=.20 else 'normal'
        if self.base.rising is not None or recovered:
            r.posture='Возможное восстановление'
            r.phase='recovery'
        if r.state=='Нет движения':r.phase='inactive'
        if r.event=='alert':r.phase='fall'
        if not self.active and not recovered:r.state=r.posture
        return r
