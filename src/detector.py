"""Причинный детектор. Для решения используются только текущая и прошлые позы."""
from collections import deque
from dataclasses import dataclass
from math import atan2, degrees, dist, hypot, isfinite


@dataclass(frozen=True)
class Pose:
    sx: float
    sy: float
    hx: float
    hy: float
    aspect: float  # ширина / высота прямоугольника по опорным точкам

    @property
    def length(self):
        return hypot(self.sx-self.hx, self.hy-self.sy)

    @property
    def angle(self):
        return degrees(atan2(abs(self.sx-self.hx), self.hy-self.sy))


@dataclass
class Result:
    ms: int
    incident: int
    state: str
    event: str | None = None
    angle: float | None = None
    drop: float | None = None
    speed: float | None = None
    frame: object = None
    pose: Pose | None = None


class Detector:
    def __init__(self):
        self.window = deque()
        self.prev_ms = -1
        self.number = 0
        self.active = self.inactive = False
        self.recovery = self.anchor = self.before = None

    def step(self, t, p):
        if t <= self.prev_ms:
            raise ValueError('Время должно строго возрастать.')
        if t-self.prev_ms > 250 or p is None:
            self.anchor = self.recovery = None
            self.window.clear()
        self.prev_ms = t
        r = Result(t, self.number, 'Поза неизвестна', pose=p)
        if p is None:
            return r
        if not all(map(isfinite, vars(p).values())) or p.length < 1:
            raise ValueError('Некорректные точки тела.')
        r.angle = p.angle
        r.state = 'Наблюдение'
        while self.window and t-self.window[0][0] > 850:
            self.window.popleft()
        candidates = [(u, q) for u, q in self.window if t-u >= 150 and q.angle <= 35]
        if candidates:
            u, q = min(candidates, key=lambda x: x[1].hy)
            r.drop = (p.hy-q.hy)/q.length
            r.speed = r.drop*1000/(t-u)
            tilted = p.angle >= 45 and p.angle-q.angle >= 23
            wider = p.aspect >= q.aspect*1.25 or p.angle >= 63
            lateral = tilted and wider and r.drop >= 0.43 and r.speed >= 0.60
            # При движении к камере проекция оси торса может оставаться почти вертикальной.
            frontal = (p.angle >= 12 and p.aspect >= max(0.95, 1.8*q.aspect)
                       and r.drop >= 0.85 and r.speed >= 1.0
                       and (p.sy-q.sy)/q.length >= 1.1)
            if not self.active and (lateral or frontal):
                self.active = True
                self.inactive = False
                self.number += 1
                self.before = q
                r.incident = self.number
                r.event = 'alert'
        self.window.append((t, p))
        if self.active:
            b = self.before
            low = p.hy > b.hy+0.28*b.length and (p.angle >= 45 or p.aspect >= 0.95)
            upright = p.angle < 25 and p.hy < b.hy+0.22*b.length
            if upright:
                if self.recovery is None:
                    self.recovery = t
                if t-self.recovery >= 500:
                    r.state, r.event = 'Восстановление', 'recovered'
                    self.active = self.inactive = False
                    self.recovery = self.anchor = None
                    self.window.clear()
                    return r
            else:
                self.recovery = None
            if not low:
                self.anchor = None
            else:
                if self.anchor is None or max(
                    dist((p.hx, p.hy), (self.anchor[1].hx, self.anchor[1].hy)),
                    dist((p.sx, p.sy), (self.anchor[1].sx, self.anchor[1].sy))
                ) > 0.14*b.length:
                    self.anchor = (t, p)
                elif not self.inactive and t-self.anchor[0] >= 1200:
                    self.inactive = True
                    r.event = 'inactive'
            r.state = 'Возможное падение' if r.event == 'alert' else (
                'Нет движения' if low and t-self.anchor[0] >= 1200 else
                'Низкая поза' if low else 'Инцидент открыт')
        return r
