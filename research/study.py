"""Сравнение на 20 событиях разработки. Функции обучения не получают контрольные наблюдения."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

from collections import Counter
import csv
import json
import hashlib
import numpy as np
from motion import Motion, DetectorV2, NAMES, rules, decision, energy, score_model
from research.extract_features import CACHE,RUN
from model import ROOT,HASHES
from research.rule_pipeline import CONFIG

SEED=151318
COMBOS={'real':(), 'real+UE4':('UE4',), 'real+OF':('OmniFall',),'real+both':('UE4','OmniFall')}
ALGS=('logistic','forest','boost')


def read(file):
    with file.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))


def write(file,rows):
    file.parent.mkdir(parents=True,exist_ok=True)
    with file.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0])
        w.writeheader()
        w.writerows(rows)


def metrics(rows):
    y=np.array([int(r['truth']) for r in rows])
    z=np.array([int(r['prediction']) for r in rows])
    tp,tn,fp,fn=[int(((y==a)&(z==b)).sum()) for a,b in [(1,1),(0,0),(0,1),(1,0)]]
    return dict(n=len(rows),TP=tp,TN=tn,FP=fp,FN=fn,accuracy=(tp+tn)/len(rows),
                precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)


def observation(record):
    name=record['sequence']
    key=name if record['source']=='URFD' else record['source']+'_'+name
    vectors=[]
    count=0
    d=Motion()
    with np.load(CACHE/'full'/(key+'.npz')) as file:
        times=file['ms']
        for t,a in zip(times,file['poses']):
            obs,x,_=d.step(int(t),a)
            count+=int(obs is not None)
            if x is not None:
                vectors.append((int(t),x))
    record.update(vectors=vectors,n=len(times),valid=count)
    record['peak']=max(vectors,key=lambda row:energy(row[1])) if vectors else None
    return record


def training():
    from research.external import pilot
    real=[]
    for prefix in ['fall','adl']:
        for i in range(1,11):
            name=f'{prefix}-{i:02d}'
            real.append(observation(dict(sequence=name,group=name,truth=int(prefix=='fall'),
                                         source='URFD',fold=(i-1)%5)))
    external=[observation(dict(sequence=r['sequence'],group=r['group'],truth=int(r['truth']),
                               source=r['source'],fold=-1)) for r in pilot()]
    rows=real+external
    counts=[]
    data=[]
    for source in ('URFD','UE4','OmniFall'):
        for y in (0,1):
            part=[r for r in rows if r['source']==source and r['truth']==y]
            counts.append(dict(source=source,truth=y,records=len(part),
                with_features=sum(r['peak'] is not None for r in part),
                frames=sum(r['n'] for r in part),valid=sum(r['valid'] for r in part)))
    for r in rows:
        rec={k:r[k] for k in ('sequence','group','truth','source','fold','n','valid')}
        rec.update(peak_ms=r['peak'][0] if r['peak'] else None)
        rec.update(dict(zip(NAMES,r['peak'][1] if r['peak'] else [None]*len(NAMES))))
        data.append(rec)
    write(RUN/'training_counts.csv',counts)
    write(RUN/'training_peaks.csv',data)
    return real,external


def export_tree(model,forest):
    tree=model.tree_
    values=tree.value[:,0]
    if forest:
        v=values[:,1]/np.maximum(values.sum(axis=1),1e-12)
    else:
        v=values[:,0]
    return dict(left=tree.children_left.tolist(),right=tree.children_right.tolist(),
                feature=tree.feature.tolist(),threshold=tree.threshold.tolist(),value=v.tolist())


def fit(rows,kind):
    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import RandomForestClassifier,GradientBoostingClassifier
    from sklearn.preprocessing import StandardScaler
    valid=[r for r in rows if r['peak'] is not None]
    counts=Counter((r['source'],r['truth']) for r in valid)
    sources={r['source'] for r in valid}
    if len(counts)!=2*len(sources):
        raise ValueError('Не у всех источников есть примеры обоих классов')
    # Единая суммарная масса 16 в каждом обучении, затем равные доли источников и классов.
    weight=np.array([16/(2*len(sources)*counts[r['source'],r['truth']]) for r in valid])
    x=np.array([r['peak'][1] for r in valid])
    y=np.array([r['truth'] for r in valid])
    if kind=='logistic':
        scaler=StandardScaler().fit(x,sample_weight=weight)
        classifier=LogisticRegression(alpha=1,max_iter=500,random_state=SEED)
        classifier.fit(scaler.transform(x),y,sample_weight=weight)
        m={'kind':kind,'mean':scaler.mean_.tolist(),'std':scaler.scale_.tolist(),
           'coef':classifier.coef_[0].tolist(),'bias':float(classifier.intercept_[0])}
        probs=classifier.predict_proba(scaler.transform(x))[:,1]
    elif kind=='forest':
        classifier=RandomForestClassifier(n_estimators=96,max_depth=4,random_state=SEED,n_jobs=1)
        classifier.fit(x,y,sample_weight=weight)
        m={'kind':kind,'trees':[export_tree(tr,True) for tr in classifier.estimators_]}
        probs=classifier.predict_proba(x)[:,1]
    else:
        classifier=GradientBoostingClassifier(n_estimators=40,max_depth=2,learning_rate=.08,
                                               random_state=SEED,init='zero')
        classifier.fit(x,y,sample_weight=weight)
        m={'kind':kind,'trees':[export_tree(tr[0],False) for tr in classifier.estimators_],
           'bias':0.,'rate':.08}
        probs=classifier.predict_proba(x)[:,1]
    # В приложение не передаётся исполняемый pickle.
    computed=np.asarray([score_model(m,v) for v in x])
    assert np.allclose(probs,computed,atol=1e-6), (kind,probs[:10],computed[:10],np.max(abs(probs-computed)))
    return m


def predict(r,policy):
    first=next((t for t,x in r['vectors'] if decision(x,policy)),None)
    return dict(sequence=r['sequence'],fold=r['fold'],truth=r['truth'],prediction=int(first is not None),
                first_ms=first)


def profile_files():
    """Одни и те же файлы при фиксации и повторной проверке эксперимента."""
    folder = Path(__file__).resolve().parent
    return {
        'motion.py': ROOT / 'src/motion.py',
        'detector.py': ROOT / 'src/detector.py',
        'pose_geometry.py': ROOT / 'src/pose_geometry.py',
        'pose_engine.py': ROOT / 'src/pose_engine.py',
        'rule_pipeline.py': folder / 'rule_pipeline.py',
        'study.py': folder / 'study.py',
        'selection.json': CONFIG,
    }


def experiment():
    real,ext=training()
    predictions=[]
    comparisons=[]
    base=[r for r in read(ROOT/'evidence/runs/results.csv') if r['split']=='dev']
    assert {r['sequence'] for r in base}=={r['sequence'] for r in real}
    comparisons.append(dict(algorithm='V1',train='real',**metrics(base)))
    values=[predict(r,{'mode':'rules'}) for r in real]
    predictions.extend(dict(algorithm='V2-rules',train='real',**r) for r in values)
    comparisons.append(dict(algorithm='V2-rules',train='real',**metrics(values)))
    folds=[]
    for combo,sources in COMBOS.items():
        supplement=[r for r in ext if r['source'] in sources]
        collected={k:[] for kind in ALGS for k in [kind,'hybrid-'+kind]}
        for fold in range(5):
            train=[r for r in real if r['fold']!=fold]+supplement
            val=[r for r in real if r['fold']==fold]
            assert len(val)==4 and not ({r['group'] for r in train}&{r['group'] for r in val})
            assert sum(r['truth'] for r in val)==2
            folds.append(dict(train=combo,fold=fold,train_n=len(train),used=sum(r['peak'] is not None for r in train),
                validation=' '.join(r['sequence'] for r in val),overlap=0))
            for kind in ALGS:
                m=fit(train,kind)
                for mode,threshold in [('ml',.60),('hybrid',.80)]:
                    name=kind if mode=='ml' else 'hybrid-'+kind
                    policy=dict(mode=mode,threshold=threshold,classifier=m)
                    collected[name].extend(predict(r,policy) for r in val)
        for name,rows in collected.items():
            assert len({r['sequence'] for r in rows})==20
            predictions.extend(dict(algorithm=name,train=combo,**r) for r in rows)
            comparisons.append(dict(algorithm=name,train=combo,**metrics(rows)))
    write(RUN/'folds.csv',folds)
    write(RUN/'oof_predictions.csv',predictions)
    write(RUN/'comparison.csv',comparisons)
    selected=max(comparisons[1:],key=lambda r:(r['f1'],r['recall']))
    settings=dict(mode='rules',model='full',interval_ms=60,algorithm=selected['algorithm'],
                  training=selected['train'],seed=SEED)
    if settings['algorithm']!='V2-rules':
        hy=settings['algorithm'].startswith('hybrid-')
        name=settings['algorithm'].removeprefix('hybrid-')
        model=fit(real+[r for r in ext if r['source'] in COMBOS[settings['training']]],name)
        settings.update(mode='hybrid' if hy else 'ml',classifier=model,threshold=.80 if hy else .60)
    CONFIG.write_text(json.dumps(settings,indent=2),encoding='utf8')
    print('Выбор на разработке',selected)
    freeze={name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in profile_files().items()}
    freeze['model']=HASHES['full']
    (RUN/'frozen.json').write_text(json.dumps(freeze,indent=2),encoding='utf8')


if __name__=='__main__':
    from arguments import Parser
    Parser(description=__doc__).parse_args()
    experiment()
