"""Воспроизводимый поток оценённых ориентиров без хранения декодированных изображений."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import csv,hashlib,json,time,os,shutil,subprocess
from datetime import datetime
from collections import defaultdict,deque
from concurrent.futures import ThreadPoolExecutor
import cv2
import numpy as np
from model import ROOT,HASHES
from pose_projection import prepare, to_points
from research.pose_cuda import PoseCUDA, BATCH
from arguments import Parser

OUT=ROOT/'evidence/v4'
CACHE=OUT/'cache'
OF=ROOT/'data_external/OmniFall'
SEED=151318
STEP=120
CONFIG={'model':HASHES['yolo'],'size':[640,480],'step':STEP,'confidence':.30,'dtype':'fp16','backend':'torch-cu130','version':1}
CODE=hashlib.sha256(json.dumps(CONFIG,sort_keys=True).encode()).hexdigest()
MILESTONES=(200,500,1000,2000,9600)


def read(path):
    with open(path,encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))


def write(path,rows):
    tmp=Path(str(path)+'.tmp')
    with tmp.open('w',encoding='utf-8-sig',newline='') as f:
        out=csv.DictWriter(f,fieldnames=rows[0])
        out.writeheader()
        out.writerows(rows)
    tmp.replace(path)


def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def omni_jobs():
    labels=defaultdict(list)
    for r in read(OF/'labels/of-syn.csv'):
        labels[r['path']].append((int(r['label']),int(round(float(r['start'])*1000)),int(round(float(r['end'])*1000))))
    train={r['path'] for r in read(OF/'splits/syn/random/train.csv')}
    categories=defaultdict(list)
    paths=set()
    digests=set()
    for r in read(ROOT/'evidence/external/of_inventory.csv'):
        name=r['name']
        if r['split']!='train':continue
        assert name in train and name in labels and name not in paths and r['sha256_train'] not in digests
        paths.add(name)
        digests.add(r['sha256_train'])
        kind,ident=name.split('/')
        categories[kind].append(dict(source='of',sequence=ident,group=name,
            path='data_external/OmniFall/video/'+name+'.mp4',digest=r['sha256_train'],
            frames=0,truth=int(any(s[0]==1 for s in labels[name])),segments=json.dumps(sorted(labels[name])),
            category=kind))
    assert len(paths)==len(train)==9600
    for cat,rows in categories.items():
        rows.sort(key=lambda r:hashlib.sha256(f"{SEED}.{r['sequence']}".encode()).digest())
    return [categories[k][i] for i in range(max(map(len,categories.values())))
            for k in sorted(categories) if len(categories[k])>i]


def jobs(part,partial=False):
    if part=='of':return omni_jobs()
    if part=='ue':
        from research.expand import ue4
        return [{**r,'source':'ue'} for r in ue4()]
    if part in ('train','val','external'):
        from research import expand
        return [{**r,'source':part} for r in (expand.test() if part=='external' else {'train':expand.real_train,'val':expand.real_val}[part](partial=partial))]
    if part=='cauca':
        from research import external_real
        return [{**r,'source':'cauca'} for r in external_real.pilot()]
    if part in ('dev','retro'):
        return [dict(source=part,sequence=r['sequence'],group=r['sequence'],truth=int(r['truth']),
                     frames=int(r['frames']),path='input/video/URFD/processed/'+r['sequence']+'-cam0-rgb',
                     digest=sha(ROOT/'input/video/URFD/raw'/(r['sequence']+'-cam0-rgb.zip')))
                for r in read(ROOT/'evidence/runs/results.csv') if (r['split']=='dev')==(part=='dev')]
    raise ValueError(part)


def cache_file(row):
    return CACHE/row['source']/(row['sequence']+'.npz')


def valid(row):
    try:
        with np.load(cache_file(row),allow_pickle=False) as data:
            t=data['ms']
            return (str(data['digest'])==row.get('digest','') and str(data['code'])==CODE
                    and t.size>0 and (np.diff(t)>=STEP).all() and data['poses'].shape==(len(t),33,3)
                    and np.isfinite(data['poses']).all())
    except Exception:return False


def video_frames(path):
    # AV1 без аппаратного преобразования цветов. Выгружаем только выбранные кадры.
    import av
    with av.open(str(path)) as clip:
        stream=clip.streams.video[0]
        stream.codec_context.thread_count=1
        prev=used=-200
        n=0
        for n,f in enumerate(clip.decode(stream),1):
            t=round(f.pts*f.time_base*1000)
            if t<=prev:
                raise ValueError('Нарушена шкала времени')
            prev=t
            if t-used<STEP:
                yield n,t,None
                continue
            used=t
            yield n,t,f.to_ndarray(format='bgr24')
        if not n or (stream.frames and stream.frames!=n):
            raise ValueError('Неполное чтение видео')


def load(row):
    t0=time.perf_counter()
    path=ROOT/row['path']
    if row['source']=='of' and path.is_file() and row.get('digest') and sha(path)!=row['digest']:
        raise ValueError('Неверная SHA-256')
    if row['source'] in ('dev','retro'):
        from media import pngs
        stream=pngs(row['sequence'])
    elif row['source']=='ue':
        from research.expand import frames
        stream=frames({**row,'source':'UE4'})
    elif row['source'] in ('external','cauca','train','val'):
        from media import video
        stream=video(path)
    else:
        stream=video_frames(path)
    times=[]
    data=[]
    n=0
    for _,ms,frame in stream:
        n+=1
        if times and ms-times[-1]<STEP:continue
        bgr,geometry=prepare(frame)
        times.append(ms)
        data.append(bgr)
    if n==0 or (int(row.get('frames',0)) and n!=int(row['frames'])):raise ValueError('Число кадров')
    return times,np.stack(data),geometry,n,time.perf_counter()-t0


def utilization():
    import psutil
    try:
        gpu=subprocess.check_output(['nvidia-smi','--query-gpu=utilization.gpu,utilization.decoder,memory.used',
                '--format=csv,noheader,nounits'],text=True,timeout=4).strip()
    except Exception:gpu='нет данных'
    return dict(cpu_percent=psutil.cpu_percent(),gpu_percent_decoder_mem=gpu,free_gib=round(shutil.disk_usage(ROOT).free/2**30,2))


def main():
    parser=Parser(description=__doc__)
    parser.add_argument('--part',choices=['dev','retro','of','ue','external','cauca','train','val'],default='of',help='набор')
    parser.add_argument('--limit',type=int,default=0,help='ограничение числа рядов')
    parser.add_argument('--workers',type=int,default=4,help='потоки чтения')
    parser.add_argument('--ready',action='store_true',help='только уже доступные файлы train/val')
    args=parser.parse_args()
    part=args.part
    assert 1<=args.workers<=8 and args.limit>=0
    (CACHE/part).mkdir(exist_ok=True,parents=True)
    records=jobs(part,args.ready)
    if args.limit:records=records[:args.limit]
    write(OUT/(part+'_order.csv'),records)
    (OUT/'pose_config.json').write_text(json.dumps(CONFIG,indent=2),encoding='utf8')
    path=OUT/(part+'_status.csv')
    prior={r['sequence']:r for r in read(path)} if path.exists() else {}
    todo=[]
    for i,r in enumerate(records):
        key=r['sequence']
        if not valid(r):
            todo.append((i,r))
        elif key not in prior or prior[key]['state']!='ok':
            with np.load(cache_file(r)) as arr:
                prior[key]=dict(sequence=key,state='ok',decoded=int(arr['decoded']),used=len(arr['ms']),
                            known=int((arr['poses'][:,[11,12,23,24],2].min(axis=1)>=.25).sum()),
                            decode_s='',infer_s='',error='')
    if not todo:
        write(path,list(prior.values()))
        print('Все записи проверены в кэше',len(records));return
    print('Осталось',len(todo),'из',len(records),flush=True)
    cv2.setNumThreads(1)
    gpu=PoseCUDA()
    util=utilization()
    start=time.perf_counter()
    total=0
    new=0
    failed=0
    with ThreadPoolExecutor(args.workers) as pool:
        q=deque()
        iterator=iter(todo)
        def submit():
            item=next(iterator,None)
            if item:q.append((*item,pool.submit(load,item[1])))
        for _ in range(args.workers+1):submit()
        while q:
            i,r,future=q.popleft()
            code=r['sequence']
            try:
                times,data,geometry,n,dt=future.result()
                submit()
                infer=time.perf_counter()
                raw=np.concatenate([gpu(data[j:j+BATCH]) for j in range(0,len(data),BATCH)])
                poses=to_points(raw,geometry)
                if not np.isfinite(poses).all():raise ValueError('Неопределённые координаты')
                ti=time.perf_counter()-infer
                file=cache_file(r)
                tmp=file.with_suffix('.tmp.npz')
                np.savez(tmp,ms=times,poses=poses,decoded=n,code=CODE,digest=r.get('digest',''),geometry=geometry)
                tmp.replace(file)
                total+=len(times)
                prior[code]=dict(sequence=code,state='ok',decoded=n,used=len(times),
                    known=int((poses[:,[11,12,23,24],2].min(axis=1)>=.25).sum()),
                    decode_s=round(dt,5),infer_s=round(ti,5),error='')
                del data
            except Exception as e:
                if future.exception() is not None:submit()
                prior[code]=dict(sequence=code,state='failed',decoded=0,used=0,known=0,
                                 decode_s=0,infer_s=0,error=type(e).__name__+' '+str(e)[:160])
                failed+=1
            new+=1
            if new%25==0 or new==len(todo) or i+1 in MILESTONES or new==1:
                elapsed=time.perf_counter()-start
                util=utilization()
                progress=dict(msk=datetime.now().astimezone().isoformat(timespec='seconds'),total=len(records),
                    done=len(records)-len(todo)+new,errors=failed,cache=len(records)-len(todo),
                    elapsed=round(elapsed,2),fps=round(total/elapsed,2),
                    eta=round((len(todo)-new)*elapsed/new),**util)
                print(json.dumps(progress,ensure_ascii=False),flush=True)
                write(path,list(prior.values()))
                with (OUT/(part+'_progress.jsonl')).open('a',encoding='utf8') as fp:
                    print(json.dumps(progress,ensure_ascii=False),file=fp)
                if failed>=5 or util['free_gib']<5:raise RuntimeError('Проверьте журнал и свободное место')
    if failed:raise SystemExit(1)


if __name__=='__main__':main()
