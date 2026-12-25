"""Проверка выбранных в study правил и классических классификаторов с MediaPipe Full."""
import json
from pathlib import Path

import cv2
import numpy as np
from model import FULL as MODEL
from pose_engine import Engine, packet
from motion import DetectorV2
from pose_geometry import draw


CONFIG=Path(__file__).with_name('selection.json')


def policy():
    if CONFIG.is_file():
        return json.loads(CONFIG.read_text(encoding='utf8'))
    return {'mode':'rules'}


def render(item,frame,raw,active):
    points={k:(int(round(x)),int(round(y))) for k,(x,y,q) in raw.items() if q>=.25}
    if item.pose is None:
        points={}
    blank=np.full_like(frame,(53,37,22))
    if 0 in points:
        radius=max(4,int(item.pose.length*.19))
        cv2.circle(blank,points[0],radius,(242,245,245),2,cv2.LINE_AA)
    item.original=frame
    item.frame=draw(frame.copy(),points,active)
    item.skeleton=draw(blank,points,active)
    return item


def process(frames,model=MODEL,*,settings=None,visual=True,observer=None):
    detector=DetectorV2(policy() if settings is None else settings)
    prev=None
    with Engine(model) as net:
        for i,ms,frame in frames:
            if prev is not None and ms-prev<60:
                if ms<=prev:
                    raise ValueError('Нарушена последовательность времени.')
                continue
            prev=ms
            raw=net(frame,ms)
            a=packet(raw)
            item=detector.step(ms,a)
            item.index=i
            if observer is not None:
                observer(ms,a)
            yield render(item,frame,raw,detector.active) if visual else item
