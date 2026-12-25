"""Причинные признаки V2, правило тревоги и жизненный цикл инцидента."""
from collections import deque
from dataclasses import dataclass
import math
import numpy as np
from detector import Result,Pose

NAMES=('hip_drop','hip_speed','shoulder_drop','shoulder_speed','head_drop','head_level',
       'torso_angle','angle_change','angular_speed','aspect','aspect_gain','knee_level',
       'ankle_level','height_ratio','body_spread','confidence','span_s','peak_speed','bridged')
CORE=[11,12,23,24]


@dataclass
class Sample:
    t:int
    pose:Pose
    head:float
    knee:float
    ankle:float
    height:float
    width:float
    q:float
    filled:bool=False


def measure(t,a):
    conf=a[:,2]
    q=float(min(conf[CORE]))
    if q<.25 or float(np.mean(conf[CORE]))<.45 or not np.isfinite(a).all():
        return None
    shoulder,hip=a[11:13,:2].mean(axis=0),a[23:25,:2].mean(axis=0)
    sx,sy,hx,hy=map(float,(*shoulder,*hip))
    L=math.hypot(sx-hx,sy-hy)
    if L<12:
        return None
    def level(ids,fallback):
        vals=[float(a[j,1]) for j in ids if conf[j]>=.25]
        return sum(vals)/len(vals) if vals else fallback
    head=level([0,2,5,7,8],sy+.3*(sy-hy))
    knee=level([25,26],hy)
    ankle=level([27,28],knee)
    pts=a[[i for i in [0,*CORE,25,26,27,28] if conf[i]>=.25],:2]
    w,h=map(float,np.ptp(pts,axis=0))
    return Sample(t,Pose(sx,sy,hx,hy,w/max(1,h)),head,knee,ankle,h,w,q)


def blend(a,b,k,t,filled):
    mix=lambda x,y:x+k*(y-x)
    p=Pose(*(mix(u,v) for u,v in zip(vars(a.pose).values(),vars(b.pose).values())))
    return Sample(t,p,*(mix(getattr(a,f),getattr(b,f)) for f in ('head','knee','ankle','height','width')),
                  min(a.q,b.q) if filled else b.q,filled)


class Motion:
    """Пропуск сам по себе никогда не запускает решение. Мост строится при возврате точек."""
    def __init__(self,smooth=True,bridge=True):
        self.history=deque()
        self.smooth=smooth
        self.bridge=bridge
        self.missing=False
        self.last=-1

    def step(self,t,a):
        if t<=self.last:
            raise ValueError('Метки времени должны возрастать.')
        self.last=t
        s=measure(t,a)
        hist=self.history
        if hist and t-hist[-1].t>260:
            hist.clear()
        if s is None:
            self.missing=True
            return None,None,None
        if hist:
            old=hist[-1]
            dt=t-old.t
            if self.missing:
                # Только после появления второй наблюдаемой границы, без пересмотра решений.
                ratio=s.pose.length/old.pose.length
                dy=math.hypot(s.pose.hx-old.pose.hx,s.pose.hy-old.pose.hy)/old.pose.length
                if (not self.bridge or min(s.q,old.q)<.4 or not .55<=ratio<=1.8
                    or dy>1.3 or dt>240):
                    hist.clear()
                else:
                    hist.append(blend(old,s,.5,(old.t+t)//2,True))
            if hist and self.smooth:
                gain=1-math.exp(-dt/(50 if s.q>=.55 else 90))
                s=blend(old,s,gain,t,False)
        self.missing=False
        while hist and t-hist[0].t>1850:
            hist.popleft()
        hist.append(s)
        p=s.pose
        cand=[z for z in hist if not z.filled and 140<=t-z.t<=1850 and z.pose.angle<=55]
        if not cand:
            return s,None,None
        # Предпочитаем недавнюю опору при быстром падении, допускаем длинный переход.
        def score(z):
            b=z.pose
            return (p.hy-b.hy+.55*(p.sy-b.sy))/b.length - .00025*(t-z.t)
        b=max(cand,key=score)
        before=b.pose
        L=before.length
        dt=(t-b.t)/1000
        drop=(p.hy-before.hy)/L
        sd=(p.sy-before.sy)/L
        hd=(s.head-b.head)/L
        delta=p.angle-before.angle
        peak=max(((p.hy-z.pose.hy)*1000/L/(t-z.t) for z in hist if 115<=t-z.t<=500),default=0.)
        x=[drop,drop/dt,sd,sd/dt,hd,(s.head-p.hy)/L,p.angle,delta,delta/dt,p.aspect,
           p.aspect/max(.15,before.aspect),(s.knee-p.hy)/L,(s.ankle-p.hy)/L,
           s.height/max(1,b.height),s.width/L,s.q,dt,peak,
           float(any(z.filled and z.t>=b.t for z in hist))]
        return s,np.asarray(x,dtype=float),b


def rules(x):
    d,v,sd,sv,hd,level,angle,da,av,aspect,gain,knee,ankle,ratio,spread,q,dt,peak,gap=x
    # Для наклона без спуска не хватает движения таза. При обычной посадке ось остаётся близкой к вертикальной.
    side=(angle>=49 and da>=19 and sd>=.78 and d>=.34 and
          (v>=.55 or peak>=1.15 or (d>=.76 and dt>=.85)) and
          (aspect>=.88 or (angle>=69 and ratio<=.78)))
    front=(d>=.78 and sd>=1.05 and v>=.65 and hd>=1.0 and
           (aspect>=.90 or (ratio<.58 and abs(ankle)<.62 and peak>=2.0)) and gain>=1.48)
    return bool(side or front)


def gate(x):
    return bool(x[0]>=.2 and x[2]>=.43 and (x[6]>=32 or x[9]>=.7 or x[13]<.66))


def energy(x):
    # Один представитель движения на обучающую запись, класс известен только для целого ряда.
    return x[0]+.65*x[2]+.16*min(3,x[17])+.30*min(2,x[9])+.003*x[6]


def score_model(m,x):
    if m['kind']=='logistic':
        z=sum((v-a)/s*w for v,a,s,w in zip(x,m['mean'],m['std'],m['coef']))+m['bias']
        return 1/(1+math.exp(-max(-60,min(60,z))))
    def vote(tree):
        j=0
        while tree['left'][j]>=0:
            col=tree['feature'][j]
            j=tree['left'][j] if float(np.float32(x[col]))<=tree['threshold'][j] else tree['right'][j]
        return tree['value'][j]
    out=sum(vote(tr) for tr in m['trees'])
    if m['kind']=='forest':
        return out/len(m['trees'])
    return 1/(1+math.exp(-max(-60,min(60,m['bias']+m['rate']*out))))


def decision(x,policy):
    if x is None:
        return False
    if policy['mode']=='rules':
        return rules(x)
    prediction=gate(x) and score_model(policy['classifier'],x)>=policy['threshold']
    return bool(prediction or (policy['mode']=='hybrid' and rules(x)))


class DetectorV2:
    def __init__(self,policy=None):
        self.policy=policy or {'mode':'rules'}
        self.extractor=Motion()
        self.number=0
        self.before=self.anchor=self.rising=None
        self.inactive=False
        self.last=-1

    @property
    def active(self):
        return self.before is not None

    def step(self,t,a):
        sample,x,b=self.extractor.step(t,a)
        if t-self.last>260 or sample is None:
            self.anchor=self.rising=None
        self.last=t
        r=Result(t,self.number,'Поза неизвестна')
        r.quality=0.
        r.vector=x
        if sample is None:
            return r
        p=sample.pose
        r.pose=p
        r.quality=sample.q
        r.angle=p.angle
        r.state='Наблюдение'
        if x is not None:
            r.drop,r.speed=map(float,x[:2])
            if not self.active and decision(x,self.policy):
                self.before=b.pose
                self.inactive=False
                self.number+=1
                r.incident=self.number
                r.event='alert'
        if not self.active:
            return r
        ref=self.before
        L=ref.length
        if p.angle<28 and p.hy<ref.hy+.24*L:
            if self.rising is None:
                self.rising=t
            if t-self.rising>=500:
                r.event,r.state='recovered','Восстановление'
                self.anchor=self.rising=self.before=None
                self.extractor.history.clear()
                return r
        else:
            self.rising=None
        low=p.hy>ref.hy+.25*L and (p.angle>=44 or p.aspect>=.90)
        if not low:
            self.anchor=None
        elif (self.anchor is None or max(math.hypot(p.hx-self.anchor.pose.hx,p.hy-self.anchor.pose.hy),
                                     math.hypot(p.sx-self.anchor.pose.sx,p.sy-self.anchor.pose.sy))>.16*L):
            self.anchor=sample
        quiet=low and t-self.anchor.t>=1200
        if quiet and not self.inactive:
            r.event='inactive'
            self.inactive=True
        r.state=('Возможное падение' if r.event=='alert' else 'Нет движения' if quiet else
                 'Низкая поза' if low else 'Инцидент открыт')
        return r
