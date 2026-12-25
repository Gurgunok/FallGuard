"""Кэш оценённых поз без изображений. Никаких имён файлов на входе модели."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import csv
import time
import numpy as np
from arguments import Parser
from media import pngs
from model import ROOT
from pose_engine import Engine,NAMES,CORE,packet

RUN=ROOT/'evidence/v3'
CACHE=RUN/'poses'


def extract(name,model,stream,interval=60):
    folder=CACHE/model
    folder.mkdir(exist_ok=True,parents=True)
    file=folder/(name+'.npz')
    if not file.exists():
        t0=time.perf_counter()
        times=[]
        obs=[]
        count=0
        with Engine(NAMES[model]) as engine:
            for _,ms,frame in stream:
                count+=1
                if times and ms-times[-1]<interval:
                    continue
                points=engine(frame,ms)
                times.append(ms)
                obs.append(packet(points))
        elapsed=time.perf_counter()-t0
        if not obs:
            raise ValueError('Нет декодированных кадров')
        tmp=file.with_suffix('.tmp.npz')
        np.savez_compressed(tmp,ms=times,poses=obs,elapsed=elapsed,decoded=count,interval=interval)
        tmp.replace(file)
    with np.load(file) as data:
        if int(data['interval'])!=interval:
            raise ValueError('Другой шаг в кэше. Выберите отдельный каталог.')
        conf=data['poses'][:,CORE,2]
        cuts=conf.min(axis=1)
        n=len(cuts)
        return [name,model,int(data['decoded']),n,int((cuts>=.45).sum()),
                int((cuts>=.25).sum()),float(data['elapsed']),n/float(data['elapsed'])]


def main():
    parser=Parser(description=__doc__)
    parser.add_argument('--model',choices=list(NAMES),required=True,help='вариант сети')
    parser.add_argument('--part',choices=['dev','retro','external','UE4','OmniFall'],default='dev',help='часть эксперимента')
    args=parser.parse_args()
    if args.part in ('dev','retro'):
        ids=[f'{p}-{i:02d}' for p,end in [('fall',30),('adl',40)] for i in range(1,end+1)
             if (i<=10)==(args.part=='dev')]
        jobs=((name,pngs(name)) for name in ids)
    else:
        from research.external import pilot,frames
        jobs=((row['source']+'_'+row['sequence'],frames(row)) for row in pilot()
              if args.part in ('external',row['source']))
    RUN.mkdir(exist_ok=True,parents=True)
    with (RUN/f'{args.part}_{args.model}.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['sequence','model','decoded','inferred','core45','core25','seconds','fps'])
        for name,stream in jobs:
            row=extract(name,args.model,stream)
            writer.writerow(row)
            f.flush()
            print(*row,flush=True)


if __name__=='__main__':
    main()
