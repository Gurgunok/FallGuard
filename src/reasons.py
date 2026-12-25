"""Снимок причины при первичной тревоге. Изображения, координаты и реквизиты чата не сохраняются."""
import json
import math


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS evidence_reason(
        incident_id INTEGER PRIMARY KEY REFERENCES incidents(id), data TEXT NOT NULL
        CHECK(length(data)<=65536))""")


def _number(x):
    return float(x) if type(x) in (float,int) and math.isfinite(x) else None


def _numbers(info,keys):
    return {k:_number(info.get(k)) for k in keys}


def capture(c,key,item):
    d=getattr(item,'diagnostic',None)
    if not isinstance(d,dict) or d.get('ms')!=item.ms:return
    fields=('angle','quality','gap_count','confidence_min','score','threshold','window_shoulder','window_hip')
    snap=_numbers(d,fields)
    snap['method']=d.get('method') if d.get('method') in ('temporal','V2','adaptive') else 'unknown'
    snap['motion']=bool(d.get('motion'))
    snap['eligible']=bool(d.get('eligible'))
    snap['tracking']=d.get('tracking') if d.get('tracking') in ('согласовано','повторный захват') else 'нет сведений'
    from motion import NAMES
    snap['core']=_numbers(d.get('core',{}),NAMES)
    snap['history']=[_numbers(row,('t','q','angle','interval','drop','velocity'))
                     for row in d.get('history',[])[-80:] if item.ms-5000<=row.get('t',-9999)<=item.ms]
    text=json.dumps(snap,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    if len(text)<=65536:
        c.execute('INSERT OR IGNORE INTO evidence_reason(incident_id,data) VALUES(?,?)',(key,text))


def num(x,prec=2):
    return 'нет данных' if x is None else f'{x:.{prec}f}'.replace('.',',')


def why(c,key):
    r=c.execute("""SELECT i.*,r.source,r.origin,e.data FROM incidents i JOIN runs r ON r.id=i.run_id
                   LEFT JOIN evidence_reason e ON e.incident_id=i.id WHERE i.id=?""",(key,)).fetchone()
    if not r:return 'Событие отсутствует в журнале.'
    t=r['first_ms']
    lines=[f"Происшествие № {key}   ·   Сеанс № {r['run_id']}",r['source'],
           f"Первая тревога   {r['created'].replace('T',' ')}",
           f"От начала источника   {t//60000:02d}:{(t//1000)%60:02d},{t%1000:03d}"]
    if not r['data']:
        return '\n'.join(lines+['','Для этой записи признаки срабатывания недоступны.',
             'Последующая поза человека не объясняет движение в момент сигнала.'])
    snap=json.loads(r['data'])
    x=snap['core']
    lines+=['',f"Качество точек в момент сигнала   {num(snap['quality'])}. Это не вероятность падения.",
            f"Непрерывность   {snap['tracking']}. Пропусков позы за сеанс   {num(snap['gap_count'],0)}."]
    if snap['method']=='temporal':
        lines += ['Временная ветвь. Логистическая регрессия, окно до 750 мс.',
                  f"Отклик {num(snap['score'],4)} при пороге {num(snap['threshold'])}.",
                  f"Снижение плеч {num(snap['window_shoulder'])} L (от 0,16), таза {num(snap['window_hip'])} L (от 0,08).",
                  'Есть допустимая пара наблюдений и движение корпуса.',
                  'Дополнительно нужен наклон от 24°, его рост от 12° или снижение таза от 0,45 L.']
    elif snap['method']=='V2' and x and all(v is not None for v in x.values()):
        lateral=(x['torso_angle']>=49 and x['angle_change']>=19 and x['shoulder_drop']>=.78 and
               x['hip_drop']>=.34 and (x['hip_speed']>=.55 or x['peak_speed']>=1.15 or
               (x['hip_drop']>=.76 and x['span_s']>=.85)) and (x['aspect']>=.88 or
               (x['torso_angle']>=69 and x['height_ratio']<=.78)))
        lines += (['Правила движения. Боковое движение.',
                   'Угол от 49°, изменение от 19°, спуск плеч от 0,78 L и таза от 0,34 L.',
                   'Скорость от 0,55 L/с, пик от 1,15 L/с или спуск от 0,76 L за 0,85 с и более.',
                   'Отношение ширины к высоте от 0,88 либо угол от 69° и высота до 0,78 исходной.']
                  if lateral else ['Правила движения. Снижение при малом видимом наклоне.',
                   'Таз от 0,78 L, скорость от 0,65 L/с, плечи от 1,05 L, голова от 1 L.',
                   'Рост пропорции от 1,48 раза. Ширина / высота от 0,90 или все три условия ниже.',
                   'Высота меньше 0,58 исходной, |уровень лодыжек| меньше 0,62 L, пик от 2 L/с.',
                   f"Уровень лодыжек {num(x['ankle_level'])} L."])
    else:
        lines.append('Неизвестный вариант решения.')
    if x.get('hip_drop') is not None:
        lines += [f"Интервал {num(x['span_s'])} с. Угол {num(snap['angle'],1)}°, изменение {num(x['angle_change'],1)}°.",
               f"Спуск таза {num(x['hip_drop'])} L, плеч {num(x['shoulder_drop'])} L, головы {num(x['head_drop'])} L.",
               f"Скорость {num(x['hip_speed'])} L/с, пик {num(x['peak_speed'])} L/с.",
               f"Пропорция {num(x['aspect'])}, рост {num(x['aspect_gain'])}, доля высоты {num(x['height_ratio'])}."]
    else:
        lines.append(f"Наклон {num(snap['angle'],1)}°. Вертикальная опорная поза не найдена.")
    history=snap['history']
    if snap['method']=='temporal':
        lines+=['Пара измерений для проверки спуска и опорная поза правила могут различаться.']
    lines+=['','L — длина торса опорной позы на изображении.']
    if history:
        lines+=[f"Последние {len(history)} измерений до сигнала включительно. С позой {sum(v['angle'] is not None for v in history)}.",
                f"Наибольший интервал {num(max(row['interval'] or 0 for row in history),0)} мс.",
                'Время, мс    Угол, °    Качество точек']
        for row in history[-8:]:
            lines.append(f"{num(row['t'],0)}       {num(row['angle'],1)}       {num(row['q']) if row['angle'] is not None else 'нет позы'}")
    return '\n'.join(lines)

