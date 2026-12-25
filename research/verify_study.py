"""Оценка после заморозки. Не импортирует классификаторы обучения и не рассылает сообщений."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import csv
import json
import hashlib
from statistics import median
from time import perf_counter
import numpy as np
from model import ROOT,FULL
from media import pngs
from research.rule_pipeline import process
from research.reference_pipeline import process as reference
from research.study import read,write,metrics,RUN,profile_files


def check():
    config=json.loads((RUN/'frozen.json').read_text(encoding='utf8'))
    files = {**profile_files(), 'model': FULL}
    if set(config) != set(files):
        raise RuntimeError('Состав профиля не совпадает. Нужен протокол соответствующего эксперимента.')
    for key,value in config.items():
        path=files[key]
        if hashlib.sha256(path.read_bytes()).hexdigest()!=value:
            raise RuntimeError('После фиксации изменён '+key)


def match(alarms,left,right):
    if left in ('',None):
        return None,len(alarms),None
    left,right=int(left),int(right)
    good=next((t for t in alarms if left<=t<right),None)
    return int(good is not None),len(alarms)-int(good is not None),None if good is None else good-left


def one(data,version,row,stream):
    name=row['sequence']
    folder=RUN/'trace'/version
    folder.mkdir(exist_ok=True,parents=True)
    records=[]
    alarms=[]
    state=[]
    decoded=0
    def counter():
        nonlocal decoded
        for seq,t,im in stream:
            decoded+=1
            yield seq,t,im
    start=perf_counter()
    for r in (process if version=='V2' else reference)(counter()):
        if r.event=='alert':
            alarms.append(r.ms)
        if r.event:
            state.append(f'{r.event}@{r.ms}')
        records.append(dict(ms=r.ms,known=int(r.pose is not None),angle=r.angle,drop=r.drop,
                            velocity=r.speed,quality=getattr(r,'quality',None),state=r.state,
                            event=r.event,incident=r.incident))
    dt=perf_counter()-start
    assert decoded==int(row['frames']) and records
    write(folder/(name+'.csv'),records)
    known=sum(r['known'] for r in records)
    hit,extra,latency=(None,None,None) if data=='URFD' else match(alarms,row['fall_start_ms'],row['fall_end_ms'])
    return dict(data=data,version=version,sequence=name,group=row.get('group',name),
                truth=int(row['truth']),prediction=int(bool(alarms)),decoded=decoded,frames=len(records),
                known=known,seconds=dt,alarms=len(alarms),first_ms=alarms[0] if alarms else None,
                events=' '.join(state),start_ms=row.get('fall_start_ms'),end_ms=row.get('fall_end_ms'),
                hit=hit,extra=extra,latency_ms=latency)


def baseline(row):
    return dict(data='URFD',version='V1',sequence=row['sequence'],group=row['sequence'],
                truth=int(row['truth']),prediction=int(row['prediction']),decoded=int(row['frames']),
                frames=int(row['frames']),known=int(row['frames'])-int(row['unknown']),seconds=float(row['seconds']),
                alarms=int(row['alarms']),first_ms=row['first_alarm_ms'],events=row['events'],
                start_ms=None,end_ms=None,hit=None,extra=None,latency_ms=None)


def aggregate(rows):
    s=metrics(rows)
    total=sum(int(r['frames']) for r in rows)
    decoded=sum(int(r['decoded']) for r in rows)
    known=sum(int(r['known']) for r in rows)
    seconds=sum(float(r['seconds']) for r in rows)
    s.update(decoded=decoded,frames=total,known=known,availability=known/total,seconds=seconds,
             fps=total/seconds,decoded_fps=decoded/seconds,
             errors=[r['sequence'] for r in rows if int(r['truth'])!=int(r['prediction'])])
    if rows[0]['data']=='CAUCAFall':
        tp=sum(int(r['hit'] or 0) for r in rows)
        fp=sum(int(r['extra']) for r in rows)
        fn=sum(int(r['truth']) for r in rows)-tp
        times=[int(r['latency_ms']) for r in rows if r['latency_ms'] not in (None,'')]
        s.update(event_TP=tp,event_FP=fp,event_FN=fn,event_recall=tp/(tp+fn),
                 event_precision=tp/(tp+fp) if tp+fp else None,event_f1=2*tp/(2*tp+fp+fn),
                 latency_ms=times,median_ms=median(times) if times else None)
    return s


def main():
    check()
    from research import external_real
    allrows=[]
    stats={}
    originals=[r for r in read(ROOT/'evidence/runs/results.csv') if r['split']=='test']
    for data,version,rows in [('CAUCAFall','V2',external_real.pilot()),('CAUCAFall','V1',external_real.pilot()),
                              ('URFD','V1',originals),('URFD','V2',originals)]:
        check()
        part=[]
        for r in rows:
            if data=='URFD' and version=='V1':
                item=baseline(r)
            else:
                stream=pngs(r['sequence']) if data=='URFD' else external_real.frames(r)
                item=one(data,version,r,stream)
            print(data,version,item['sequence'],item['truth'],item['events'],item['latency_ms'],flush=True)
            part.append(item)
            allrows.append(item)
            write(RUN/'predictions.csv',allrows)
        stats[data+'_'+version]=aggregate(part)
        print(stats[data+'_'+version],flush=True)
        (RUN/'summary.json').write_text(json.dumps(stats,indent=2),encoding='utf8')
    check()


if __name__=='__main__':
    from arguments import Parser
    Parser(description=__doc__).parse_args()
    main()
