"""Потоковые измерения. Валидация и тест физически разделены, тест доступен после фиксации."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import hashlib
import time
import json
import numpy as np
from media import video,pngs
from model import ROOT,FULL,HASHES
from arguments import Parser
from research.prepare_poses import OUT,read,sha,write
from pose_engine import Engine,packet
from temporal_runtime import StreamPose,predict,eligible
from temporal_features import geometry,windows
from observation_states import Tracker

GRID=(.50,.65,.80,.90,.97)
RUNTIME=ROOT/'src/runtime.json'


def frozen():
    protocol = OUT / 'selected.json'
    if not protocol.is_file():
        raise FileNotFoundError('Нет протокола зафиксированного эксперимента. См. research/README.md.')
    cfg=json.loads(protocol.read_text(encoding='utf8'))
    for f,h in cfg['hashes'].items():
        if sha(ROOT/f)!=h:raise RuntimeError('После фиксации изменён '+f)
    return cfg


def records(part,partial=False):
    from research import expand
    if part=='val':return expand.real_val(partial=partial)
    if part=='cases':
        return [dict(sequence=path.stem,path=path.relative_to(ROOT).as_posix(),digest=sha(path))
                for path in [*(ROOT/f'data_external/OmniFall/video/fall/{x}.mp4'
                         for x in ('fall_ch_003','fall_ch_013','fall_to_060')),
                         ROOT/'data_external/CAUCAFall/test/FallBackwardsS8.avi']]
    frozen()
    if part=='test':return expand.test()
    if part=='retro':return [r for r in read(ROOT/'evidence/runs/results.csv') if r['split']=='test']
    if part=='cauca':
        from research import external_real
        return external_real.pilot()
    raise ValueError(part)


def cache_path(part,row):
    return OUT/'online'/part/(row['sequence']+'.npz')


def stream(part,r):
    return pngs(r['sequence']) if part=='retro' else video(ROOT/r['path'])


def collect(part,only_ready=False,include_yolo=True):
    rows=records(part,only_ready)
    runner=None
    for r in rows:
        digest=(sha(ROOT/'input/video/URFD/raw'/(r['sequence']+'-cam0-rgb.zip')) if part=='retro'
                else sha(ROOT/r['path']))
        if r.get('digest') and digest!=r['digest']:raise ValueError('Изменилось исходное видео')
        key=hashlib.sha256((digest+HASHES['full']+HASHES['yolo']+'60/120/v4').encode()).hexdigest()
        file=cache_path(part,r)
        file.parent.mkdir(exist_ok=True,parents=True)
        if file.exists():
            try:
                with np.load(file) as z:
                    if (str(z['key'])==key and len(z['times'])==len(z['mp'])
                      and (not include_yolo or len(z['ind'])==len(z['yp'])>0)
                      and np.isfinite(z['mp']).all() and np.isfinite(z['yp']).all()):continue
            except Exception:pass
        times=[]
        mp=[]
        yp=[]
        ind=[]
        frames=0
        if include_yolo and runner is None:runner=StreamPose()
        start=time.perf_counter()
        with Engine(FULL) as engine:
            for _,ms,frame in stream(part,r):
                frames+=1
                if times and ms-times[-1]<60:continue
                mp.append(packet(engine(frame,ms)))
                if include_yolo and (not ind or ms-times[ind[-1]]>=120):
                    ind.append(len(times))
                    yp.append(runner(frame))
                times.append(ms)
        elapsed=time.perf_counter()-start
        assert len(times)>0 and (not r.get('frames') or frames==int(r['frames']))
        tmp=file.with_suffix('.tmp.npz')
        np.savez(tmp,key=key,mp=mp,yp=yp,times=times,ind=np.asarray(ind,dtype=int),decoded=frames,seconds=elapsed)
        tmp.replace(file)
        print(part,r['sequence'],frames,len(times),len(yp),round(elapsed,3),flush=True)


def statistics(rows):
    tp,tn,fp,fn=[sum((int(r['truth']),int(r['pred']))==pair for r in rows)
                 for pair in ((1,1),(0,0),(0,1),(1,0))]
    score=lambda a,b:round(a/b,8) if b else 0.
    z=dict(n=len(rows),TP=tp,TN=tn,FP=fp,FN=fn,accuracy=score(tp+tn,len(rows)),
           precision=score(tp,tp+fp),recall=score(tp,tp+fn),f1=score(2*tp,2*tp+fp+fn),
           unknown=sum(not int(r['known']) for r in rows))
    if any(str(r['left']) not in ('','None') for r in rows):
        hit=sum(int(r['matched']) for r in rows)
        miss=tp+fn-hit
        extra=sum(int(r['signals']) for r in rows)-hit
        times=[int(r['latency']) for r in rows if str(r['latency']) not in ('','None')]
        z.update(event_tp=hit,event_fp=extra,event_fn=miss,event_precision=score(hit,hit+extra),
              event_recall=score(hit,hit+miss),event_f1=score(2*hit,2*hit+extra+miss),
              median_ms=float(np.median(times)) if times else None)
    return z


def result(r,signals,known,total):
    start=r.get('fall_start_ms','')
    end=r.get('fall_end_ms','')
    good=[s for s in signals if start!='' and int(start)<=s<int(end)]
    return dict(sequence=r['sequence'],group=r.get('group',r['sequence']),truth=int(r['truth']),
                pred=int(bool(signals)),known=int(known),steps=int(total),first_ms=signals[0] if signals else None,
                signals=len(signals),alarms_ms=' '.join(map(str,signals)),left=start,right=end,
                matched=int(bool(good)),latency=good[0]-int(start) if good else None,
                status='тревога' if signals else 'нет сигнала' if known else 'недостаточно наблюдений')


class Case:
    def __init__(self,row,part):
        self.row=row
        with np.load(cache_path(part,row),allow_pickle=False) as z:
            self.t=z['times']
            self.a=z['mp']
            self.ind=z['ind']
            self.y=z['yp']
            self.frames=int(z['decoded'])
            self.seconds=float(z['seconds'])
        self.memo={}
        self.base=self.replay('v2')
        self.adaptive=self.replay('adaptive')
        self.windows={}
        if len(self.ind):
            t=self.t[self.ind]
            x,good,_=geometry(t,self.y)
            for ms in (750,1500):
                w,use=windows(t,x,good,ms)
                self.windows[ms]=(w,use,eligible(w))

    def replay(self,mode,idx=()):
        key=(mode,tuple(idx))
        if key in self.memo:return self.memo[key]
        active=set(idx)
        tr=Tracker(mode)
        signals=[]
        known=0
        trace=[]
        for i,(t,a) in enumerate(zip(self.t,self.a)):
            r=tr.step(int(t),a,i in active)
            known+=int(r.pose is not None)
            if r.event=='alert':signals.append(int(t))
            trace.append((int(t),r.phase,r.posture,r.event or '',r.incident,r.signal_method))
        pred=result(self.row,signals,known,len(self.t))
        if not idx:
            self.has_pose=np.array([bool(z[1] not in ('outside','unknown')) for z in trace])
        self.memo[key]=pred
        return pred

    def alarms(self,score,threshold,ms,hybrid):
        _,use,phys=self.windows[ms]
        alarm=use&phys&(score>=threshold)
        if hybrid:
            idx=tuple(int(i) for i in self.ind[alarm] if self.has_pose[i])
            if not idx:return self.base
            return self.replay('v2',idx)
        # Отдельная модель для сравнения. Новый сигнал после 600 мс наблюдаемого выхода.
        signals=[]
        open_event=False
        last=None
        for t,ok,positive in zip(self.t[self.ind],use,alarm):
            if not ok:
                last=None
                continue
            if positive:
                if not open_event:signals.append(int(t))
                last=None
                open_event=True
            elif open_event:
                if last is None:last=int(t)
                if t-last>=600:open_event=False
        return result(self.row,signals,int(use.sum()),len(use))


if __name__=='__main__':
    p=Parser(description=__doc__)
    p.add_argument('--part',choices=['val','test','cases','retro','cauca'],default='val',help='часть эксперимента')
    p.add_argument('--ready',action='store_true',help='подготовить доступную часть валидации')
    args=p.parse_args()
    collect(args.part,args.ready)
