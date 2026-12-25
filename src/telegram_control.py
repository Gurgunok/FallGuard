"""Авторизованные действия владельца, служебные сводки и сообщения о разрыве связи."""
from datetime import datetime
import math
import re
import time

from journal import EVENTS, MARKS, apply_mark, setting, save
from telegram_api import BotError
from telegram_media import (stamp, binding, request_available, request_video, video_problem, allowed_source,
                         QUEUED, SENT, BUSY, UNKNOWN, CANCELLED, EXPIRED)

COMMANDS = {
    '/help': 'доступные команды',
    '/status': 'состояние наблюдения и возраст последнего кадра',
    '/cameras': 'профили камер и состояние потока',
    '/last': 'последнее происшествие',
    '/history': 'до пяти последних происшествий',
    '/stats': 'сводка за 24 часа',
}
STATES = {
    'connecting': 'подключение', 'live':'наблюдение активно',
    'gap':'временный разрыв', 'disconnected':'наблюдение прервано',
    'reconnecting':'переподключение', 'stopped':'наблюдение остановлено',
}


def _now(value):
    return datetime.fromtimestamp(value).astimezone().strftime('%d.%m.%Y %H:%M:%S')


def _current(c):
    from camera_health import runtime_status
    sample=runtime_status(c)
    rid=sample.get('run_id')
    if rid is not None:
        row=c.execute("""SELECT camera_id FROM runs WHERE id=? AND origin='camera' AND mode='camera'""",
                      (rid,)).fetchone()
        if not row or sample.get('camera_id')!=row['camera_id']:
            return {'state':'stopped','age':None,'run_id':None,'camera_id':None,'updated':None}
    return sample


def _situation(status,now):
    age=status.get('age')
    age=age if isinstance(age,(float,int)) and math.isfinite(age) and age>=0 else None
    state=status.get('state')
    timeout=max(1.,float(status.get('timeout') or 5.))
    try:
        updated=now-datetime.fromisoformat(status.get('updated')).timestamp()
    except (TypeError,ValueError,OverflowError,OSError):
        updated=None
    if state=='live':
        if (age is None or updated is None or updated < -2 or updated>timeout
                or age>=timeout or not status.get('run_id')):
            state='disconnected'
        elif age>min(1.0,timeout*.5):
            state='gap'
    text=STATES.get(state,'нет подтверждённых данных')
    freshness='нет данных' if age is None else f'{age:.1f} с'.replace('.',',')
    return text,freshness


def _rows(c,generation,since=None):
    sql="""SELECT i.id,i.state,i.created,i.mark,cam.device_index,n.status transport,
                    n.code kind,l.low_ms
             FROM incidents i JOIN runs r ON r.id=i.run_id
             JOIN cameras cam ON cam.id=r.camera_id
             LEFT JOIN low_episodes l ON l.incident_id=i.id
             JOIN notifications n ON n.incident_id=i.id AND n.code=COALESCE(l.kind,'alert')
             WHERE r.origin='camera' AND r.mode='camera'
             AND (n.code='alert' OR (l.low_demo=0 AND ?='1'))
             AND n.channel='telegram' AND n.generation=?"""
    args=[setting(c,'low_outbound'),generation]
    if since is not None:
        sql+=' AND julianday(i.created)>=julianday(?,\'unixepoch\')'
        args.append(since)
    return sql,args


def _safe_name(name,index):
    # Отправляем только подпись профиля, без примечаний, имён видео и персональных справочников.
    s=' '.join(str(name).split()).strip()
    if any(v in s for v in ('/','\\',':','@')) or len(s)>70 or not s:
        return f'Камера № {index}'
    return s


def _command(c,generation,command,clock=time.time):
    if command not in COMMANDS:return None
    if command=='/help':
        return 'FallGuard\n'+'\n'.join(f'{key} — {value}' for key,value in COMMANDS.items())+(
            '\nДоступны только данные камер этой привязки. Приложение должно работать и иметь доступ к сети.'
            '\nДистанционный запуск камеры и просмотр прямого эфира недоступны.')
    now=clock()
    stamp_now='Сводка на '+_now(now)+' по времени компьютера.'
    if setting(c,'live')!='1':
        return f'{stamp_now}\nОповещения для камер выключены. Доступ к сведениям о наблюдении закрыт.'
    if command in ('/status','/cameras'):
        sample=_current(c)
        state,age=_situation(sample,now)
        lines=[stamp_now]
        if command=='/status':
            sql,args=_rows(c,generation)
            counts=c.execute(f"""SELECT count(*),coalesce(sum(mark IS NULL),0)
                               FROM ({sql}) WHERE mark IS NULL OR mark='ack'""",args).fetchone()
            lines.extend([f'Состояние: {state}', f'Последний кадр: {age}',
                          f'Незавершённых происшествий: {counts[0]}, из них без решения: {counts[1]}.'])
        else:
            cameras=c.execute('SELECT id,name,device_index FROM cameras ORDER BY id LIMIT 41').fetchall()
            if not cameras:lines.append('Нет профилей камер.')
            for row in cameras[:40]:
                name=_safe_name(row['name'],row['device_index'])
                text=state if row['id']==sample.get('camera_id') else 'нет активного потока'
                lines.append(f'{name} — {text}')
            if len(cameras)>40:lines.append('Показаны первые 40 профилей.')
            lines.append('Список профилей не подтверждает наличие оборудования.')
        if sample.get('updated'):lines.append('Обновление источника: '+stamp(sample['updated']))
        return '\n'.join(lines)
    if command=='/stats':
        sql,args=_rows(c,generation,now-86400)
        data=c.execute(f"""SELECT COUNT(*) total,COUNT(*) FILTER(WHERE kind='low') low,
                           COUNT(*) FILTER(WHERE mark IS NULL) pending,
                           COUNT(*) FILTER(WHERE mark='ack') accepted,
                           COUNT(*) FILTER(WHERE mark='false') rejected,
                           COUNT(*) FILTER(WHERE mark='resolved') resolved FROM ({sql})
                           WHERE julianday(created)<=julianday(?, 'unixepoch')""",
                       [*args,now]).fetchone()
        total=data['total']
        if not total:return stamp_now+'\nЗа последние 24 часа происшествий камеры нет.'
        return (f"{stamp_now}\nЗа 24 часа происшествий: {total}.\n"
                f"Возможных падений: {total-data['low']}. Длительная низкая поза без сигнала о падении: {data['low']}.\n"
                f"Без решения: {data['pending']}. Принято: {data['accepted']}.\n"
                f"Ложных тревог: {data['rejected']}. Помощь оказана: {data['resolved']}.")
    sql,args=_rows(c,generation)
    rows=c.execute(sql+' ORDER BY i.id DESC LIMIT ?', [*args,1 if command=='/last' else 5]).fetchall()
    if not rows:return stamp_now+'\nВ этой привязке нет происшествий камеры.'
    from journal_low import duration_text
    def description(r):
        state=EVENTS[r['state']]
        if r['kind']=='low':
            text=f"{EVENTS['low']} · {duration_text(r['low_ms'])}"
            return text if r['state']=='low' else text+' · '+state
        return state
    return '\n'.join([stamp_now]+[
        f"№ {r['id']} · {stamp(r['created'])} · Камера № {r['device_index']}\n"
        f"{description(r)} · {MARKS.get(r['mark'],'Без решения')} · Доставка: {r['transport']}"
        for r in rows])


def _owner(c,user,chat):
    return (chat.get('type')=='private' and type(chat.get('id')) is int
            and type(user.get('id')) is int and chat['id']==user['id']
            and str(chat['id'])==setting(c,'chat') and str(user['id'])==setting(c,'user')
            and user.get('is_bot') is False)


def keyboard(generation,key,decision=None,include_video=False):
    actions=[]
    if not decision:actions.append(('ack','Принять'))
    if decision not in ('resolved','false'):
        actions.extend([('false','Ложная тревога'),('resolved','Помощь оказана')])
    if include_video:actions.append(('video','Просмотреть запись'))
    return {'inline_keyboard':[[{'text':text,'callback_data':f'fg:{generation}:{key}:{code}'}]
                               for code,text in actions]}


def _accept(c,generation,update,clock):
    """Фиксация смещения, решения или постановки запроса видео одной транзакцией."""
    offset=update.get('update_id')
    if type(offset) is not int or offset<0:return None
    with c:
        c.execute('BEGIN IMMEDIATE')
        auth=binding(c,generation)
        if not auth or offset<int(setting(c,'offset','0')):return None
        save(c,offset=offset+1)
        if 'message' in update:
            msg=update['message']
            if not _owner(c,msg.get('from',{}),msg.get('chat',{})):return None
            cmd=msg.get('text','')
            if cmd not in COMMANDS:return None
            # Не хранить команду и ответы. Разовые ответы не дублируются после перезапуска.
            answer=_command(c,generation,cmd,clock)
            return auth,'sendMessage',{'text':answer,'chat_id':int(setting(c,'chat'))},True,cmd
        q=update.get('callback_query',{})
        msg=q.get('message',{})
        bot=msg.get('from',{})
        query_id=q.get('id')
        if (not _owner(c,q.get('from',{}),msg.get('chat',{})) or
                bot.get('is_bot') is not True or str(bot.get('id'))!=setting(c,'bot')
                or not isinstance(query_id,str) or not query_id or len(query_id)>256):
            return None
        if not isinstance(q.get('data'),str):return None
        m=re.fullmatch(r'fg:([a-f0-9]{16}):([1-9][0-9]{0,17}):(ack|false|resolved|video)',q['data'])
        if not m or m[1]!=generation or type(msg.get('message_id')) is not int:return None
        key,action=int(m[2]),m[3]
        row=c.execute("""SELECT r.origin,r.mode,n.code FROM notifications n
                        JOIN incidents i ON i.id=n.incident_id JOIN runs r ON r.id=i.run_id
                        WHERE n.generation=? AND n.incident_id=? AND n.message_id=?
                          AND n.status='Принято API' AND n.channel='telegram'""",
                      (generation,key,msg['message_id'])).fetchone()
        if not row or not allowed_source(c,row['origin'],row['mode'],row['code'],key):return None
        if action=='video':
            if row['mode']=='test' or row['code']=='low':return None
            changed=request_video(c,key,generation,now=clock())
            text='Запись поставлена в очередь' if changed else (video_problem(c,key,generation) or 'Нет доступа')
        else:
            changed=apply_mark(c,key,action,generation+':'+query_id)
            text='Записано' if changed else 'Без изменений'
        return auth,'answerCallbackQuery',{'callback_query_id':query_id,'text':text},changed,''


def handle_update(c,generation,update,api=None,clock=time.time):
    accepted=_accept(c,generation,update,clock)
    if not accepted:return False
    auth,method,params,changed,cmd=accepted
    if api is not None and auth==binding(c,generation):
        # Между формированием сводки и отправкой могло быть отозвано разрешение.
        if cmd not in ('','/help') and setting(c,'live')!='1':
            params['text']='Разрешение на оповещения камеры выключено.'
        api.call(method,**params)
    return changed


def refresh_buttons(c,generation,api,seen,clock=time.time):
    """Обновление существующих сообщений, без новых записей в чат."""
    auth=binding(c,generation)
    if not auth:return False
    rows=c.execute("""SELECT n.id,n.message_id,n.incident_id,n.code,r.origin,r.mode,i.mark,
                             tm.status video_state,k.revision
                    FROM notifications n JOIN incidents i ON i.id=n.incident_id
                    LEFT JOIN telegram_keyboards k ON k.notification_id=n.id
                    JOIN runs r ON r.id=i.run_id LEFT JOIN telegram_media tm
                         ON tm.kind='video' AND tm.incident_id=i.id AND tm.generation=n.generation
                    WHERE n.channel='telegram' AND n.generation=? AND n.status='Принято API'
                        AND n.message_id IS NOT NULL AND (n.code='low' OR i.mark IS NOT NULL OR tm.dispatch='request')
                    ORDER BY n.id DESC""",(generation,)).fetchall()
    for r in rows:
        key,mid=r['incident_id'],r['message_id']
        active=allowed_source(c,r['origin'],r['mode'],r['code'],key)
        if r['code']=='low' and active and not r['mark'] and r['revision'] is None:continue
        video=bool(active and r['video_state']=='По запросу' and request_available(c,key,generation))
        sign=(r['mark'],video,active)
        if seen.get(mid)==sign:continue
        revision=f"{r['mark'] or 'open'}/{int(video)}/{int(active)}"
        if r['revision']==revision:
            seen[mid]=sign
            continue
        if active and not r['mark'] and r['video_state']=='Подготовка':continue
        if auth!=binding(c,generation):return False
        markup=keyboard(generation,key,r['mark'],video) if active else {'inline_keyboard':[]}
        try:
            api.call('editMessageReplyMarkup',chat_id=int(setting(c,'chat')),
                     message_id=mid,reply_markup=markup)
        except BotError as e:
            if e.kind in ('network','limit'):raise
            # Удалённое сообщение или неизменившаяся клавиатура не требуют повторов.
        with c:
            c.execute("""INSERT INTO telegram_keyboards(notification_id,revision) VALUES (?,?)
                         ON CONFLICT(notification_id) DO UPDATE SET revision=excluded.revision""",
                      (r['id'],revision))
        seen[mid]=sign
        return True
    return False


def outage(journal,outage_id,run_id,restored=False,duration_s=0.,clock=time.time):
    """Технические события никогда не поступают в таблицу происшествий."""
    if journal.simulation or not journal.service:return False
    c=journal.db
    with c:
        c.execute('BEGIN IMMEDIATE')
        generation=setting(c,'generation')
        auth=binding(c,generation)
        if not auth or setting(c,'live')!='1':return False
        which='restored' if restored else 'open'
        if not c.execute("""SELECT 1 FROM outages o JOIN runs r ON r.id=o.run_id
                            WHERE o.id=? AND o.run_id=? AND o.resolution=? AND
                            r.mode='camera' AND r.origin='camera'""",(outage_id,run_id,which)).fetchone():
            return False
        now=clock()
        inserted=c.execute("""INSERT OR IGNORE INTO telegram_outages
                        (outage_id,run_id,generation,binding,restored,duration_s,created,expires,status)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                        (outage_id,run_id,generation,auth,int(restored),max(0.,duration_s),now,now+90,QUEUED))
        return bool(inserted.rowcount)


def _outage_allowed(c,generation,r,clock):
    if r['expires']<=clock() or binding(c,generation)!=r['binding'] or setting(c,'live')!='1':
        return False
    runtime=_current(c)
    if runtime.get('run_id')!=r['run_id']:return False
    current=c.execute("SELECT resolution FROM outages WHERE id=? AND run_id=?",
                      (r['outage_id'],r['run_id'])).fetchone()
    if not current:return False
    if not r['restored']:
        return current[0]=='open' and runtime['state'] in ('disconnected','reconnecting')
    return (current[0]=='restored' and _situation(runtime,clock())[0]==STATES['live']
            and bool(c.execute("""SELECT 1 FROM telegram_outages
                    WHERE outage_id=? AND restored=0 AND generation=? AND status=?""",
                    (r['outage_id'],generation,SENT)).fetchone()))


def send_outage(c,generation,api,clock=time.time):
    if not binding(c,generation):return False
    if not c.execute("""SELECT 1 FROM telegram_outages WHERE generation=? AND status=?
                         AND retry_at<=? LIMIT 1""",(generation,QUEUED,clock())).fetchone():
        return False
    def mark(status,old,error=''):
        return c.execute("""UPDATE telegram_outages SET status=?,error=?
                        WHERE outage_id=? AND restored=? AND generation=? AND status=?""",
                        (status,error,r['outage_id'],r['restored'],generation,old))
    with c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute("""SELECT n.*,o.started,o.ended,cam.device_index FROM telegram_outages n
                  JOIN outages o ON o.id=n.outage_id AND o.run_id=n.run_id
                  JOIN runs stream ON stream.id=n.run_id JOIN cameras cam ON cam.id=stream.camera_id
                  WHERE n.generation=? AND n.status=? AND n.retry_at<=?
                        AND stream.mode='camera' AND stream.origin='camera'
                  ORDER BY n.created,n.restored LIMIT 1""",(generation,QUEUED,clock())).fetchone()
        if not r:return False
        if not _outage_allowed(c,generation,r,clock):
            mark(EXPIRED if clock()>=r['expires'] else CANCELLED,QUEUED)
            return True
        cid=int(setting(c,'chat'))
        mark(BUSY,QUEUED)
        c.execute("""UPDATE telegram_outages SET attempts=attempts+1
                     WHERE outage_id=? AND restored=? AND generation=?""",
                  (r['outage_id'],r['restored'],generation))
    text=f"FallGuard · Камера № {r['device_index']}\n"
    if r['restored']:
        text+=(f"Наблюдение восстановлено\nВремя: {stamp(r['ended'])}\n"
               f"Длительность перерыва: {round(r['duration_s'])} с")
    else:
        text+=f"Наблюдение прервано\nНачало перерыва: {stamp(r['started'])}"
    text+=f"\nТехническое событие № {r['outage_id']}"
    status,error=SENT,''
    try:
        if _outage_allowed(c,generation,r,clock):
            answer=api.call('sendMessage',chat_id=cid,text=text)
            if type(answer.get('message_id')) is not int:raise BotError('unknown')
        else:status=CANCELLED
    except BotError as e:
        status,error=(UNKNOWN if e.kind=='unknown' else 'Ошибка'),str(e)
        # Повтор допустим только при однозначном отказе до приёма текста.
        if e.kind in ('network','limit') and r['attempts']<2:
            retry_at=clock()+max(e.retry_after,2**(r['attempts']+1))
            with c:
                c.execute('BEGIN IMMEDIATE')
                if retry_at>=r['expires']:
                    status=EXPIRED
                elif not _outage_allowed(c,generation,r,clock):
                    status=CANCELLED
                else:
                    c.execute("""UPDATE telegram_outages SET retry_at=?
                             WHERE outage_id=? AND restored=? AND generation=?""",
                             (retry_at,r['outage_id'],r['restored'],generation))
                    mark(QUEUED,BUSY,error)
                    return True
    except Exception:
        status,error=UNKNOWN,str(BotError('unknown'))
    with c:mark(status,BUSY,error)
    return True

