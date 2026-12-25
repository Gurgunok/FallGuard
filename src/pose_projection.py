"""Изменение размера кадра и обратная проекция координат YOLO для CPU и CUDA."""
import cv2
import numpy as np


ID=[0,2,5,7,8,11,12,13,14,15,16,23,24,25,26,27,28]


def prepare(frame):
    h,w=frame.shape[:2]
    k=min(640/w,480/h)
    ww,hh=round(w*k),round(h*k)
    x,y=(640-ww)//2,(480-hh)//2
    img=np.full((480,640,3),114,dtype=np.uint8)
    cv2.resize(frame,(ww,hh),dst=img[y:y+hh,x:x+ww])
    return img,(k,x,y,ww,hh)


def to_points(raw,geo):
    k,x,y,ww,hh=geo
    out=np.zeros((len(raw),33,3),np.float32)
    a=raw[:,5:].reshape(-1,17,3).astype(np.float32)
    valid=(raw[:,4,None]>=.30)&(a[:,:,0]>=x)&(a[:,:,0]<x+ww)&(a[:,:,1]>=y)&(a[:,:,1]<y+hh)
    a[:,:,0]=(a[:,:,0]-x)/k
    a[:,:,1]=(a[:,:,1]-y)/k
    out[:,ID,:]=np.where(valid[:,:,None],a,0)
    return out
