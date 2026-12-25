"""Отрисовка надёжных ориентиров. Фон режима приватности не зависит от исходного кадра."""
import math
import cv2
import numpy as np
from pose_geometry import LINKS

PALETTE={'normal':'00C896','low':'F5BB32','prolonged':'FF843D','fall':'EF3B36','inactive':'FF843D',
         'recovery':'35B9FF','unknown':'8295A8','outside':'8295A8','warning':'F5BB32','default':'65D9FF'}
EDGES=LINKS+[(27,29),(29,31),(28,30),(30,32)]
KEYS={i for e in EDGES for i in e}


def paint(image,points,phase,active):
    if not points:return image
    h,w=image.shape[:2]
    px=max(1.,min(w,h)/420)
    thick=max(2,round(px*1.9))
    color=PALETTE.get(phase,PALETTE['default'])
    bgr=tuple(bytes.fromhex(color)[::-1])
    dark=(31,19,9)
    aa=cv2.LINE_AA
    xy={k:(int(round(x)),int(round(y))) for k,(x,y,q) in points.items()
        if q>=.40 and 0<=x<w and 0<=y<h and (k in KEYS or k==0)}
    for a,b in EDGES:
        if a in xy and b in xy:
            cv2.line(image,xy[a],xy[b],dark,thick+2,aa)
            cv2.line(image,xy[a],xy[b],bgr,thick,aa)
    for k,z in xy.items():
        radius=max(3,round(px*(4.5 if k in (0,11,12,23,24) else 3.1)))
        cv2.circle(image,z,radius+1,dark,-1,aa)
        cv2.circle(image,z,radius,bgr,-1,aa)
        cv2.circle(image,z,max(1,radius-2),(243,245,242),-1,aa)
    if len(xy)>=4 and (active or phase in ('warning','low','prolonged')):
        xs,ys=zip(*xy.values())
        pad=round(14*px)
        size=round(17*px)
        for x,sx in [(max(3,min(xs)-pad),1),(min(w-4,max(xs)+pad),-1)]:
            for y,sy in [(max(3,min(ys)-pad),1),(min(h-4,max(ys)+pad),-1)]:
                cv2.line(image,(x,y),(x+size*sx,y),bgr,thick,aa)
                cv2.line(image,(x,y),(x,y+size*sy),bgr,thick,aa)
    return image


def render(item,frame,raw,active):
    item.original=frame
    item.points=raw
    phase=getattr(item,'phase','default')
    display='warning' if phase=='normal' and getattr(item,'risk_pending',False) else phase
    valid=raw if item.pose is not None and getattr(item,"trusted",True) else {}
    item.frame=paint(frame.copy(),valid,display,active)
    item.skeleton=paint(np.full_like(frame,(37,23,11)),valid,display,active)
    return item

