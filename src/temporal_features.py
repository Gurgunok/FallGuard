"""Причинное представление движения без обязательного вертикального начального кадра."""
import math
import numpy as np

JOINTS=[0,11,12,13,14,15,16,23,24,25,26,27,28]
CLASSES=['Иное движение','Переход падения','Поза после падения','Сидение или посадка',
         'Намеренное укладывание или лежание','Вставание','Опускание на колени или поза на коленях']
MAP={0:0,1:1,2:2,3:3,4:3,5:4,6:4,7:5,8:0,10:6,11:6,12:0,13:0,14:0,15:0}
COLUMNS=[f'j{j}_{v}' for j in JOINTS for v in ['x','y','q','visible','vx','vy']]+[
 'sin_angle','cos_angle','angle_velocity','extent_y','extent_x','aspect','knee_l','knee_r','hip_l','hip_r',
 'hip_vx','hip_vy','shoulder_vx','shoulder_vy','head_vx','head_vy','hip_ay','shoulder_ay',
 'energy','visibility','gap_s','dt_s','valid','measured_velocity','height_velocity','widening','direction_y']


def geometry(times,poses):
    """На шаге i используются только наблюдения с индексами не выше i. Импутации нет."""
    n=len(times)
    t=np.asarray(times,dtype=np.float64)*.001
    if n==0 or not np.all(np.diff(t)>0):
        raise ValueError('Ожидается непустая шкала времени без повторов')
    a=np.asarray(poses,dtype=np.float32)[:,JOINTS].copy()
    a[~np.isfinite(a).all(axis=2)]=0
    q=a[:,:,2]
    xy=a[:,:,:2]
    mask=q>=.25
    hips=xy[:,7:9].mean(axis=1)
    shoulders=xy[:,1:3].mean(axis=1)
    body=shoulders-hips
    L=np.linalg.norm(body,axis=1)
    valid=mask[:,[1,2,7,8]].all(axis=1)&(L>=10)&(q[:,[1,2,7,8]].mean(axis=1)>=.38)
    scale=np.maximum(10,L)
    rel=(xy-hips[:,None,:])/scale[:,None,None]
    rel*=mask[:,:,None]
    dt=np.diff(t,prepend=t[0])
    denom=np.maximum(.02,dt)
    link=valid & np.roll(valid,1)&(dt<=.30)&(dt>.015)
    pair=mask & np.roll(mask,1,axis=0)&link[:,None]
    v=np.diff(xy,axis=0,prepend=xy[:1])/scale[:,None,None]/denom[:,None,None]
    v*=pair[:,:,None]
    angle=np.arctan2(np.abs(body[:,0]),-body[:,1])
    def deriv(x):
        return np.diff(x,prepend=x[0])*link/denom
    def angle3(i,j,k):
        p=xy[:,i]-xy[:,j]
        r=xy[:,k]-xy[:,j]
        m=np.linalg.norm(p,axis=1)*np.linalg.norm(r,axis=1)
        cosine=(p*r).sum(axis=1)/np.maximum(m,1.e-6)
        return np.arccos(cosine.clip(-1,1))/math.pi*(mask[:,i]&mask[:,j]&mask[:,k])
    box=np.where(mask[:,:,None],xy,-1e6).max(axis=1)-np.where(mask[:,:,None],xy,1e6).min(axis=1)
    w,h=(np.maximum(box,0)/scale[:,None]).T
    vh=v[:,7:9].mean(axis=1)
    vs=v[:,1:3].mean(axis=1)
    energy=np.linalg.norm(v,axis=2).sum(axis=1)/np.maximum(1,pair.sum(axis=1))
    seen=np.maximum.accumulate(np.where(valid,t,-10))
    gap=np.minimum(.30,t-np.r_[t[0],seen[:-1]])
    joint=np.concatenate([rel,q[:,:,None],mask[:,:,None],v/4],axis=2).reshape(n,-1)
    extra=np.column_stack([np.sin(angle),np.cos(angle),deriv(angle)/4,h/3,w/3,w/np.maximum(h,.2),
              angle3(7,9,11),angle3(8,10,12),angle3(1,7,9),angle3(2,8,10),
              vh/4,vs/4,v[:,0]/4,deriv(vh[:,1])/20*np.r_[False,link[:-1]],
              deriv(vs[:,1])/20*np.r_[False,link[:-1]],energy/4,
              mask.mean(axis=1),gap,np.minimum(dt,2),valid,link,deriv(h)/5,deriv(w)/5,
              vh[:,1]/np.maximum(.15,np.linalg.norm(vh,axis=1))])
    data=np.column_stack([joint,extra]).astype('float32')
    data[~valid,:-8]=0
    data[~valid,-3:]=0
    assert data.shape[1]==len(COLUMNS)
    return np.clip(data,-4,4),valid,energy


def labels(times,segments):
    """Размеченные интервалы полуоткрыты. Нет данных / конфликт не подменяются нормой."""
    y=np.full(len(times),-1,dtype=np.int16)
    counts=np.zeros(len(times),dtype=int)
    for code,start,end in segments:
        active=(times>=start)&(times<end)
        y[active]=MAP.get(code,-1)
        counts[active]+=1
    y[counts!=1]=-1
    return y


def windows(times,x,valid,duration):
    """Фиксированная правая граница — текущий кадр. Пропуски не заполняются будущим."""
    length=6 if duration==750 else 12
    right=np.arange(len(x))
    indices=right[:,None]+np.arange(1-length,1)
    ids=np.maximum(0,indices)
    after_break=np.maximum.accumulate(np.where(np.diff(times,prepend=times[0])>300,right,0))
    keep=(indices>=after_break[:,None])&(times[:,None]-times[ids]<=duration)
    out=x[ids]*keep[:,:,None]
    usable=valid&((valid[ids]&keep).sum(axis=1)>=2)&(x[:,COLUMNS.index('measured_velocity')]>0)
    return out,usable


def stats(x):
    channels=[COLUMNS.index(k) for k in ('sin_angle','cos_angle','angle_velocity','extent_y','aspect','knee_l','hip_l',
        'hip_vy','shoulder_vy','head_vy','hip_ay','shoulder_ay','energy','visibility','height_velocity','widening','direction_y')]
    traj=x[:,:,channels]
    return np.concatenate([x[:,-1,:],traj.mean(axis=1),traj.min(axis=1),traj.max(axis=1),
                           traj[:,-1]-traj[:,0]],axis=1)

