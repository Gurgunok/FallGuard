"""Пакетный прогон проверенного графа YOLO11n Pose из проекта. Только инференс."""
from pathlib import Path
import math
import numpy as np
import cv2
from model import FILES,checked

ID=[0,2,5,7,8,11,12,13,14,15,16,23,24,25,26,27,28]
BATCH=32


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


class PoseCUDA:
    """Вывод одного наиболее уверенного кандидата. Расширяется только размер пакета."""
    def __init__(self,batch=BATCH,half=True):
        import onnx
        import torch
        self.t=torch
        self.batch=batch
        self.dtype=torch.float16 if half else torch.float32
        self.graph=onnx.load_from_string(checked(FILES['yolo'])).graph
        self.ops=[]
        self.params={}
        arrays={x.name:onnx.numpy_helper.to_array(x) for x in self.graph.initializer}
        for name,a in arrays.items():
            t=torch.as_tensor(a.copy(),device='cuda')
            if t.is_floating_point():t=t.to(self.dtype)
            if t.ndim==4:t=t.contiguous(memory_format=torch.channels_last)
            self.params[name]=t
        uses={}
        for node in self.graph.node:
            for k in node.input:uses[k]=uses.get(k,0)+1
        for n in self.graph.node:
            kind=n.op_type
            arg={a.name:onnx.helper.get_attribute_value(a) for a in n.attribute}
            if kind=='Reshape':
                shape=list(map(int,arrays[n.input[1]]))
                assert shape[0]==1
                arg['shape']=[batch]+shape[1:]
            if kind=='Slice':
                start,end,axis=[int(arrays[x][0]) for x in n.input[1:4]]
                arg['slices']=tuple([slice(None)]*axis+[slice(start,end)])
            if kind=='Resize':
                assert arg['mode']==b'nearest' and list(arrays[n.input[2]])==[1,1,2,2]
            release=[]
            for x in n.input:
                uses[x]-=1
                if uses[x]==0 and x not in arrays:release.append(x)
            self.ops.append((kind,arg,list(n.input),list(n.output),release))
        self.static=torch.zeros(batch,480,640,3,device='cuda',dtype=torch.uint8)
        side=torch.cuda.Stream()
        side.wait_stream(torch.cuda.current_stream())
        with torch.cuda.stream(side),torch.no_grad():
            for _ in range(3):self.run()
            self.graph_exec=torch.cuda.CUDAGraph()
            with torch.cuda.graph(self.graph_exec,stream=side):
                self.answer=self.run()
        torch.cuda.current_stream().wait_stream(side)

    def run(self):
        torch=self.t
        F=torch.nn.functional
        m=dict(self.params)
        m['images']=self.static.flip(-1).permute(0,3,1,2).to(self.dtype)/255
        for op,a,keys,outputs,release in self.ops:
            v=[m[x] for x in keys]
            x=v[0]
            if op=='Conv':
                r=F.conv2d(x,v[1],v[2] if len(v)>2 else None,a['strides'],a['pads'][:2],a['dilations'],a['group'])
            elif op=='Mul':r=x*v[1]
            elif op=='Sigmoid':r=x.sigmoid()
            elif op=='Add':r=x+v[1]
            elif op=='Sub':r=x-v[1]
            elif op=='Div':r=x/v[1]
            elif op=='Concat':r=torch.cat(v,a['axis'])
            elif op=='Split':r=x.split(a['split'],a['axis'])
            elif op=='Reshape':r=x.reshape(a['shape'])
            elif op=='Transpose':r=x.permute(*a['perm'])
            elif op=='MaxPool':r=F.max_pool2d(x,a['kernel_shape'],a['strides'],a['pads'][:2])
            elif op=='Softmax':r=x.softmax(a['axis'])
            elif op=='MatMul':r=x@v[1]
            elif op=='Slice':r=x[a['slices']]
            elif op=='Resize':r=F.interpolate(x,scale_factor=2.,mode='nearest')
            else:raise ValueError(op)
            if len(outputs)==1:m[outputs[0]]=r
            else:m.update(zip(outputs,r))
            for k in release:del m[k]
        pred=m['output0']
        return pred.gather(2,pred[:,4].argmax(1)[:,None,None].expand(-1,56,1)).squeeze(2).float()

    def __call__(self,bgr):
        n=len(bgr)
        assert 0<n<=self.batch
        self.static[:n].copy_(self.t.from_numpy(bgr))
        self.graph_exec.replay()
        return self.answer[:n].cpu().numpy()


if __name__=='__main__':
    import time
    from media import pngs
    import onnxruntime as rt
    frames=[prepare(f)[0] for _,t,f in pngs('fall-01') if t%5==0][:16]
    arr=np.stack(frames)
    opt=rt.SessionOptions()
    opt.intra_op_num_threads=2
    model=rt.InferenceSession(checked(FILES['yolo']),opt,providers=['CPUExecutionProvider'])
    raw=[]
    for im in arr:
        o=model.run(None,{'images':cv2.dnn.blobFromImage(im,1/255,swapRB=True)})[0][0]
        raw.append(o[:,np.argmax(o[4])])
    gpu=PoseCUDA()
    ans=gpu(arr)
    delta=abs(np.array(raw)-ans)
    print('Кадры разработки',len(arr),'медиана / максимум расхождения балла',np.median(delta[:,4]),delta[:,4].max())
    print('Координаты, пиксели, медиана / p95',np.percentile(delta[:,5:].reshape(-1,3)[:,:2],[50,95]))
    print('Видеопамять',gpu.t.cuda.max_memory_allocated())
    assert np.median(delta[:,4])<.015 and np.median(delta[:,5:])<2
    inp=np.repeat(arr[:1],BATCH,axis=0)
    t0=time.perf_counter()
    for _ in range(60):gpu(inp)
    print('Без декодирования, кадров/с',60*BATCH/(time.perf_counter()-t0))

