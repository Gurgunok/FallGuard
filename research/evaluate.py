"""Независимые прогоны без чтения разметки детектором. Единица учёта — запись."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

from arguments import Parser
import csv
import hashlib
import json
from time import perf_counter
from model import ROOT, DIGEST
from media import pngs
from research.reference_pipeline import process


def partition():
    for prefix,total in [('fall',30),('adl',40)]:
        for i in range(1,total+1):
            yield f'{prefix}-{i:02d}', 'dev' if i <= 10 else 'test'


def run(name, split, folder):
    trace = []
    events = []
    unknown = 0
    start = perf_counter()
    for r in process(pngs(name)):
        if r.event:
            events.append((r.ms,r.event))
        unknown += r.pose is None
        trace.append([r.ms, *([None]*5 if r.pose is None else vars(r.pose).values()),
                      r.angle, r.drop, r.speed, r.state, r.event])
    elapsed = perf_counter()-start
    with (folder / (name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        out = csv.writer(f)
        out.writerow(['ms','sx','sy','hx','hy','aspect','angle','drop','speed','state','event'])
        out.writerows(trace)
    truth = int(name.startswith('fall-'))
    alarms = [t for t,e in events if e == 'alert']
    outcome = ('T' if truth == bool(alarms) else 'F') + ('P' if alarms else 'N')
    return dict(sequence=name, split=split, frames=len(trace), end_ms=trace[-1][0],
                unknown=unknown, truth=truth, prediction=int(bool(alarms)), outcome=outcome,
                first_alarm_ms=alarms[0] if alarms else None, alarms=len(alarms),
                events=' '.join(f'{e}@{t}' for t,e in events),
                seconds=round(elapsed,5), fps=round(len(trace)/elapsed,3))


def stats(rows):
    tp,tn,fp,fn = [sum(x['outcome']==c for x in rows) for c in ('TP','TN','FP','FN')]
    seconds = sum(x['seconds'] for x in rows)
    frames = sum(x['frames'] for x in rows)
    def rate(a,b):
        return round(a/b,6) if b else None
    return dict(n=len(rows), TP=tp, TN=tn, FP=fp, FN=fn,
                accuracy=rate(tp+tn,len(rows)), precision=rate(tp,tp+fp),
                recall=rate(tp,tp+fn), f1=rate(2*tp,2*tp+fp+fn),
                frames=frames, unknown=sum(x['unknown'] for x in rows),
                seconds=round(seconds,4), fps=rate(frames,seconds),
                alarms=sum(x['alarms'] for x in rows),
                errors=[x['sequence'] for x in rows if x['outcome'].startswith('F')])


def fingerprint():
    files = [ROOT / 'src' / name for name in ('detector.py', 'pose_geometry.py', 'media.py')]
    files.append(Path(__file__).with_name('reference_pipeline.py'))
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files} | {'weights': DIGEST}


def main():
    parser = Parser(description=__doc__)
    parser.add_argument('--split',choices=['dev','test','all'],default='dev',help='разработка, контроль или обе части')
    parser.add_argument('--out',type=Path,default=ROOT/'evidence/runs',metavar='ПАПКА',help='папка результатов')
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True,parents=True)
    (args.out/'config.json').write_text(json.dumps(fingerprint(),indent=2),encoding='utf8')
    with (args.out/'split.csv').open('w',encoding='utf-8-sig',newline='') as f:
        csv.writer(f).writerows([('sequence','split'),*partition()])
    rows = []
    with (args.out/'results.csv').open('w',encoding='utf-8-sig',newline='') as f:
        for name, split in partition():
            if args.split not in (split,'all'):
                continue
            row = run(name,split,args.out)
            if not rows:
                writer = csv.DictWriter(f, fieldnames=row)
                writer.writeheader()
            rows.append(row)
            writer.writerow(row)
            f.flush()
            print(name,row['outcome'],row['events'],row['unknown'],row['fps'],flush=True)
    result = {k:stats(group) for k in ('dev','test') if (group:=[r for r in rows if r['split']==k])}
    summary = json.dumps(result,indent=2)
    (args.out/'summary.json').write_text(summary,encoding='utf8')
    print(summary)


if __name__ == '__main__':
    main()
