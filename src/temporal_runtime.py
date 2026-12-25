"""Исполнение экспортированной временной модели на ЦП без pickle и без доступа к меткам."""
from collections import deque
from pathlib import Path
import numpy as np
from temporal_features import geometry,windows,stats
from model import ROOT,FILES,checked
from pose_projection import prepare,to_points


def sigmoid(z):
    return 1/(1+np.exp(-np.clip(z,-40,40)))


def read_weights(file):
    with np.load(file,allow_pickle=False) as data:
        return {k:data[k] for k in data.files}


def tree_score(m,x):
    feat=m['feature']
    idx=np.zeros((len(x),len(feat)),dtype=int)
    cols=np.arange(len(feat))[None,:]
    rows=np.arange(len(x))[:,None]
    for _ in range(int(m['depth'])):
        f=feat[cols,idx]
        left=x[rows,np.maximum(f,0)]<=m['threshold'][cols,idx]
        idx=np.where(f<0,idx,np.where(left,m['left'][cols,idx],m['right'][cols,idx]))
    y=m['value'][cols,idx]
    return y.mean(axis=1) if str(m['kind'])=='rf' else sigmoid(y.sum(axis=1)+m['bias'])


def predict(m,windows_x,with_actions=False):
    """Результат — оценка сети для правого края окна, без калибровки вероятности."""
    kind=str(m['kind'])
    x=np.asarray(windows_x,np.float32)
    if kind in ('lr','rf','gb'):
        z=stats(x)
        if kind=='lr':return sigmoid(((z-m['center'])/m['scale'])@m['coef']+m['bias'])
        return tree_score(m,z)
    if kind=='tcn':
        for j,dil in enumerate((1,2,4)):
            W=m[f'conv.{j}.weight']
            padded=np.pad(x,((0,0),(2*dil,0),(0,0)))
            x=sum(padded[:,k*dil:k*dil+x.shape[1]]@W[:,:,k].T for k in range(3))+m[f'conv.{j}.bias']
            x=np.maximum(x,0.)
        h=x[:,-1]
    else:
        hidden=m['rnn.weight_hh_l0'].shape[1]
        h=np.zeros((len(x),hidden),np.float32)
        cell=h.copy()
        for xi in x.transpose(1,0,2):
            u=xi@m['rnn.weight_ih_l0'].T+m['rnn.bias_ih_l0']
            v=h@m['rnn.weight_hh_l0'].T+m['rnn.bias_hh_l0']
            if kind=='gru':
                a,b,c=np.split(u,3,axis=1)
                e,f,g=np.split(v,3,axis=1)
                z=sigmoid(b+f)
                h=(1-z)*np.tanh(c+sigmoid(a+e)*g)+z*h
            elif kind=='lstm':
                a,b,c,d=np.split(u+v,4,axis=1)
                cell=sigmoid(b)*cell+sigmoid(a)*np.tanh(c)
                h=sigmoid(d)*np.tanh(cell)
            else:raise ValueError('Неизвестный тип модели')
    z=h@m['out.weight'].T+m['out.bias']
    result=sigmoid(z[:,0])
    return (result,z[:,1:].argmax(axis=1)) if with_actions else result


def eligible(x):
    from temporal_features import COLUMNS
    # Минимальное движение в наблюдаемой истории. Не требуется вертикальная поза.
    a=x[:,:,COLUMNS.index('energy')]
    return (a[:,-4:].max(axis=1)>=.085)


class StreamFeatures:
    def __init__(self,m):
        self.m=m
        self.duration=int(m['window_ms'])
        self.history=deque(maxlen=16)
    def step(self,ms,pose):
        self.history.append((ms,pose))
        if len(self.history)<2:return 0.,False
        times,obs=zip(*self.history)
        t=np.array(times)
        x,good,_=geometry(t,np.asarray(obs))
        w,usable=windows(t,x,good,self.duration)
        if not usable[-1]:return 0.,False
        if not eligible(w[-1:])[0]:return 0.,True
        return float(predict(self.m,w[-1:])[0]),True


class StreamPose:
    def __init__(self):
        import onnxruntime as rt
        opt=rt.SessionOptions()
        opt.intra_op_num_threads=2
        opt.inter_op_num_threads=1
        self.net=rt.InferenceSession(checked(FILES['yolo']),opt,providers=['CPUExecutionProvider'])
    def __call__(self,frame):
        import cv2
        image,geo=prepare(frame)
        inp=cv2.dnn.blobFromImage(image,1/255,swapRB=True)
        a=self.net.run(None,{'images':inp})[0][0]
        return to_points(a[:,np.argmax(a[4])][None],geo)[0]


class Streaming:
    def __init__(self,config):
        import hashlib
        path=ROOT/'models/temporal_active.npz'
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=config['sha256']:
            raise ValueError('Не найдены проверенные параметры временной модели.')
        self.pose=StreamPose()
        self.stream=StreamFeatures(read_weights(path))
        self.threshold=config['threshold']
        self.last=-1000
        self.value=0.
        self.reliable=False
    def step(self,ms,frame):
        if ms-self.last<120:return False
        self.last=ms
        self.value,self.reliable=self.stream.step(ms,self.pose(frame))
        return self.reliable and self.value>=self.threshold

