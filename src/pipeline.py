"""Единая обработка V4.2 для окна, камеры, консоли и оценки."""
import json
import math
from pathlib import Path
import cv2
import numpy as np
from detector import Result
from media import video
from model import FULL as MODEL
from pose_engine import Engine,packet
from continuity import Observations
from skeleton import render
from pipeline_v1 import extract,draw,LINKS,CORE

CONFIG=Path(__file__).with_name('runtime_v4.json')


def policy():
    if CONFIG.is_file():
        return json.loads(CONFIG.read_text(encoding='utf8'))
    return {'mode':'v2'}


def process(frames,model=MODEL,*,settings=None,visual=True,observer=None,low_options=None,defer_low=False):
    config=policy() if settings is None else settings
    detector=Observations(config['mode'],config.get('threshold',.97),low_options=low_options,defer_low=defer_low)
    scorer=None
    if config.get('temporal'):
        from temporal_runtime import Streaming
        scorer=Streaming(config)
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
            extra=scorer.step(ms,frame) if scorer is not None else False
            scored=scorer is not None and scorer.last==ms
            other=scorer.stream.history[-1][1] if scored and scorer.stream.history else None
            item=detector.step(ms,a,extra=extra,other=other,
                               score=float(scorer.value) if scored and scorer.reliable else None,
                               eligible=scored and scorer.reliable)
            if not item.trusted:
                raw={}
                if scorer is not None:scorer.stream.history.clear()
            elif detector.continuity.rebound and scorer is not None:
                scorer.stream.history.clear()
            if item.hidden_joints:
                raw={j:p for j,p in raw.items() if j not in item.hidden_joints}
            item.index=i
            item.points=raw
            if observer is not None:
                observer(ms,a)
            yield render(item,frame,raw,detector.active) if visual else item


def analyze(path,model=MODEL,*,low_options=None):
    yield from process(video(path),model,low_options=low_options)


def demo():
    """Детерминированная схема. Реальные изображения и нейросеть не участвуют."""
    detector=Observations()
    for t in range(0,7501,75):
        a=min(1.,max(0.,(t-1600)/650),max(0.,(6000-t)/1400))*math.pi/2
        hx,hy=264+round(105*math.sin(a)),248+round(140*(1-math.cos(a)))
        def loc(x,y):
            return (hx+round(x*math.cos(a)-y*math.sin(a)),
                    hy+round(x*math.sin(a)+y*math.cos(a)),1.)
        points={0:loc(0,-153)}
        for j,s in enumerate((-1,1)):
            for idx,x,y in [(11,34,-108),(13,48,-53),(15,52,5),
                            (23,22,0),(25,22,74),(27,25,152)]:
                points[idx+j]=loc(s*x,y)
        frame=np.full((480,640,3),(53,37,22),np.uint8)
        cv2.line(frame,(54,445),(586,445),(107,92,80),2)
        r=detector.step(t,packet(points))
        r.index=t//75+1
        render(r,frame,points,detector.active)
        r.original=r.frame
        yield r
