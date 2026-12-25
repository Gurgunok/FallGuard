"""Состояние наблюдения и отдельный контроль длительной низкой позы по времени источника."""
import math

HOLD_MS=500
SHORT_GAP_MS=650
STEP_MAX_MS=260
INDICATOR_MS=2000


def is_low(p):
    return (p.angle>=54 and p.aspect>=.85) or (p.angle>=72 and p.aspect>=.63)


class Warning:
    """Выход подтверждает серия измерений, а не выпадение опорной позы из окна."""
    def __init__(self):
        self.latched=False
        self.since=self.previous=None

    def apply(self,r):
        t=r.ms
        if r.identity_changed:
            self.__init__()
        if self.previous is None or t-self.previous>STEP_MAX_MS:
            self.since=None
        self.previous=t
        reason=r.phase
        if r.pose is None:
            self.since=None
            reason=r.tracking
        elif r.event=='recovered':
            self.latched=False
            self.since=None
            reason='подтверждённое восстановление'
        elif r.phase=='warning':
            self.latched=True
            self.since=None
            reason='наклон от 35° и спуск таза от 0,20 L'
        elif self.latched:
            if r.angle<28 and r.quality>=.45:
                if self.since is None:self.since=t
                if t-self.since>=HOLD_MS:
                    self.latched=False
                    reason='угол меньше 28° в течение 500 мс'
            else:self.since=None
            if self.latched and r.phase=='normal':
                r.phase='warning'
                reason='ожидание устойчивого выхода из наклона'
        r.features['phase_reason']=reason
        r.risk_pending=r.fall_pending


class LowEpisodes:
    """Суммируются только интервалы между соседними достоверными низкими позами."""
    def __init__(self,options=None):
        opts=options or {}
        seconds=opts.get('seconds',30)
        if type(seconds) is not int or not 10<=seconds<=300:
            raise ValueError('Укажите длительность от 10 до 300 секунд.')
        self.demo=opts.get('demo') is True
        self.threshold=5000 if self.demo else seconds*1000
        self.serial=0
        self.links={}
        self.reset(forget=True)

    def reset(self,forget=False):
        self.duration=0
        self.last_good=self.last_seen=self.exit_since=None
        self.in_low=False
        self.previous_low=False
        self.hits=0
        if forget:
            self.issued=None
            self.standalone=False

    def apply(self,r,*,jump=False,emit=True):
        t=r.ms
        if r.identity_changed:self.reset(forget=True)
        if jump or (self.last_seen is not None and (t<=self.last_seen or t-self.last_seen>SHORT_GAP_MS)):
            self.reset()
        r.low_threshold_ms=self.threshold
        r.low_demo=self.demo
        r.low_ms=0
        if r.event=='alert' and self.standalone:
            # Эскалация получает тот же номер, но собственную отметку первого сигнала о падении.
            self.links[r.incident]=self.issued
            self.standalone=False
        r.incident=self.links.get(r.incident,r.incident)
        if r.event=='recovered':
            self.reset(forget=True)
            r.risk_pending=False
            r.features['low_ms']=0
            return r
        reliable=r.pose is not None and r.trusted and r.quality>=.40
        if not reliable:
            self.previous_low=False
            self.exit_since=None
            if self.last_good is not None and t-self.last_good>SHORT_GAP_MS:
                self.reset()
        else:
            p=r.pose
            dt=t-self.last_seen if self.last_seen is not None else 0
            if dt>STEP_MAX_MS:self.exit_since=None
            self.last_seen=t
            # Более мягкая граница удержания, чем при входе.
            low=is_low(p) or (self.in_low and p.angle>=47 and p.aspect>=.58)
            if low:
                if self.previous_low and 0<dt<=STEP_MAX_MS:self.duration+=dt
                self.previous_low=True
                self.last_good=t
                self.hits+=1
                self.exit_since=None
                self.in_low=True
                if r.phase in ('normal','warning','low','prolonged'):
                    r.phase='prolonged' if self.duration>=INDICATOR_MS else 'low'
                    r.posture='Длительная низкая поза' if r.phase=='prolonged' else 'Низкая поза'
                    if not r.fall_pending:r.state=r.posture
                if emit and not r.event and self.issued is None and self.hits>=3 and self.duration>=self.threshold:
                    if r.fall_pending:
                        self.issued=r.incident
                    else:
                        self.serial+=1
                        self.issued=1000000+self.serial
                        self.standalone=True
                    r.incident=self.issued
                    r.event='low'
                    r.state='Длительная низкая поза. Проверьте состояние человека'
                    r.features['phase_reason']='достигнут порог квалифицированной низкой позы'
            else:
                self.previous_low=False
                upright=p.angle<35 and r.quality>=.45
                if upright:
                    if self.exit_since is None:self.exit_since=t
                    if t-self.exit_since>=HOLD_MS:
                        if self.standalone and not r.event and emit:
                            r.event='recovered'
                            r.incident=self.issued
                            r.phase='recovery'
                            r.posture=r.state='Возможное восстановление'
                        if not r.fall_pending:self.reset(forget=True)
                else:self.exit_since=None
                if self.last_good is not None and t-self.last_good>SHORT_GAP_MS:
                    self.duration=0
                    self.previous_low=self.in_low=False
                    self.hits=0
        # Не приписываем таймеру ненаблюдаемую часть интервала.
        r.low_ms=self.duration
        r.features['low_ms']=self.duration
        r.features['low_threshold_ms']=self.threshold
        r.risk_pending=bool(r.fall_pending or self.issued is not None)
        if self.standalone and not r.event:r.incident=self.issued
        return r

