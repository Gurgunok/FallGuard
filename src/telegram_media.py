"""Доставка материалов только разрешённого инцидента. В БД нет фотографий и реквизитов чата."""
from collections import OrderedDict
from contextlib import closing
from datetime import datetime
import hashlib
import threading
import time
from journal import TTL, connect, setting
from telegram_api import BotError, masked

MAX_PHOTO = 9_000_000
MAX_VIDEO = 48_000_000
CACHE_LIMIT = 12_000_000
PHOTO_LIFE = 90
VIDEO_LIFE = 300
# Один владелец, ограниченная очередь, ключ отделяет БД и поколение.
_photos = OrderedDict()
_lock = threading.Lock()
WAIT = "Подготовка"
QUEUED = "В очереди"
READY = "По запросу"
BUSY = "Отправка"
SENT = "Принято API"
CANCELLED = "Отменено"
FAILED = "Недоступно"
EXPIRED = "Истекло"
UNKNOWN = "Нет ответа API"


def migrate(c):
    """Вызывается внутри миграции журнала. По одной попытке передачи каждого типа."""
    c.execute("""
        CREATE TABLE IF NOT EXISTS telegram_media (
            incident_id INTEGER NOT NULL REFERENCES incidents(id),
            run_id INTEGER NOT NULL REFERENCES runs(id),
            generation TEXT NOT NULL, binding TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('photo','video')),
            dispatch TEXT NOT NULL CHECK(dispatch IN ('auto','request')),
            content TEXT NOT NULL CHECK(content IN ('skeleton','original')),
            created REAL NOT NULL, expires REAL NOT NULL,
            status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
            message_id INTEGER, updated REAL NOT NULL,
            PRIMARY KEY(incident_id,kind))
    """)
    c.execute("CREATE INDEX IF NOT EXISTS ix_media_due ON telegram_media(generation,status,kind,expires)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS telegram_keyboards (
            notification_id INTEGER PRIMARY KEY REFERENCES notifications(id),
            revision TEXT NOT NULL)
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS telegram_outages (
            outage_id INTEGER NOT NULL REFERENCES outages(id),
            run_id INTEGER NOT NULL REFERENCES runs(id),
            generation TEXT NOT NULL, binding TEXT NOT NULL,
            restored INTEGER NOT NULL CHECK(restored IN (0,1)),
            duration_s REAL NOT NULL CHECK(duration_s>=0),
            created REAL NOT NULL, expires REAL NOT NULL,
            status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
            PRIMARY KEY(outage_id,restored))
    """)
    fields={r[1] for r in c.execute('PRAGMA table_info(telegram_outages)')}
    if 'attempts' not in fields:
        c.execute('ALTER TABLE telegram_outages ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0')
    if 'retry_at' not in fields:
        c.execute('ALTER TABLE telegram_outages ADD COLUMN retry_at REAL NOT NULL DEFAULT 0')


def stamp(raw):
    try:
        dt = datetime.fromisoformat(raw)
        return dt.astimezone().strftime("%d.%m.%Y %H:%M:%S")
    except (ValueError, TypeError):
        return "время не установлено"


def recipient(journal):
    if journal.simulation or not binding(journal.db,setting(journal.db, "generation")):
        return "Нет привязки"
    return masked(setting(journal.db, "chat"))


def delivery_states(c, incident_id):
    values = {"photo": "Выкл.", "video": "Выкл."}
    for r in c.execute("SELECT kind, status, error, generation FROM telegram_media WHERE incident_id=?", (incident_id,)):
        values[r["kind"]] = r["status"] + (" · " + r["error"] if r["error"] else "")
        if r["kind"]=="video" and r["status"]==READY:
            values["video"]=video_problem(c,incident_id,r["generation"]) or READY
    return values


def binding(c,generation):
    """Проверка всех полей привязки без дублирования их в очередях."""
    if not generation or setting(c, "generation") != generation:
        return ""
    cid, uid, bot = (setting(c,key) for key in ("chat","user","bot"))
    if not cid.isdecimal() or int(cid)<=0 or cid!=uid or not bot.isdecimal() or int(bot)<=0:
        return ""
    return hashlib.sha256(f"{generation}/{bot}/{cid}/{uid}".encode()).hexdigest()


def low_allowed(c, incident):
    """Ранее выданный сигнал не открывает доступ к последующему падению."""
    if not incident or setting(c,'low_outbound')!='1':
        return False
    return bool(c.execute("""SELECT 1 FROM low_episodes WHERE incident_id=?
                             AND kind='low' AND low_demo=0""",(incident,)).fetchone())


def allowed_source(c, origin, mode, code, incident=None):
    if code=='low' and not low_allowed(c,incident):
        return False
    if origin=="camera" and mode=="camera":
        return setting(c,"live")=="1"
    if origin in ("upload","demo") and mode=="file":
        return code!="test"
    return mode=="test" and origin=="test" and code=="test"


def key(c,r):
    dbpath=c.execute("PRAGMA database_list").fetchone()[2]
    return (dbpath, r["generation"],r["run_id"],r["incident_id"])


def forget(c,r):
    photo_key=key(c,r)
    with _lock:
        _photos.pop(photo_key,None)


def _purge(now):
    for k in [k for k,(_,end) in _photos.items() if end<=now]:
        _photos.pop(k,None)


def _remember(c,r,payload):
    photo_key=key(c,r)
    with _lock:
        _purge(time.time())
        if len(_photos)>=8 or sum(len(data) for data,_ in _photos.values())+len(payload)>CACHE_LIMIT:
            return False
        _photos[photo_key]=(payload,r['expires'])
        return True


def set_state(c,r,status,error="",message_id=None,*,old=None):
    before=old or r["status"]
    cur=c.execute("""UPDATE telegram_media SET status=?,error=?,message_id=?,updated=?
                    WHERE incident_id=? AND run_id=? AND generation=? AND kind=? AND status=?""",
        (status,error,message_id,time.time(),r["incident_id"],r["run_id"],r["generation"],r["kind"],before))
    if r['kind']=='photo' and status not in (WAIT,QUEUED) and cur.rowcount:
        forget(c,r)
    return bool(cur.rowcount)


def _load(c,incident,kind):
    return c.execute("""SELECT x.*,i.created detected,r.mode,r.origin,n.status text_status
           FROM telegram_media x JOIN incidents i ON i.id=x.incident_id AND i.run_id=x.run_id
           JOIN runs r ON r.id=x.run_id
           JOIN notifications n ON n.incident_id=x.incident_id AND n.code='alert' AND n.channel='telegram'
             AND n.generation=x.generation
           WHERE x.incident_id=? AND x.kind=?""",(incident,kind)).fetchone()


def enqueue_media(c,incident_id,clock=time.time):
    """Одна транзакция с текстовой тревогой. Кодек и обработка байтов здесь не вызываются."""
    from incident_media import policy
    row=c.execute("""SELECT i.run_id,r.mode,r.origin,n.generation
            FROM notifications n JOIN incidents i ON i.id=n.incident_id JOIN runs r ON r.id=i.run_id
            WHERE n.incident_id=? AND n.code='alert' AND n.status='В очереди' AND n.channel='telegram'""",
                  (incident_id,)).fetchone()
    if not row or not allowed_source(c,row["origin"],row["mode"],"alert"):
        return
    auth=binding(c,row["generation"])
    if not auth:
        return
    p=policy(c)
    now=clock()
    for kind in ("photo","video"):
        if (kind=="photo" and not p['photo']) or (kind=="video" and (p['video']=='off' or p['local']=='off')):
            continue
        dispatch='auto' if kind=='photo' else p['video']
        permitted_original=not p['private'] and p['remote']=='original'
        original=permitted_original and (kind=='photo' or p['local']=='original')
        deadline=now+(PHOTO_LIFE if kind=='photo' else VIDEO_LIFE)
        c.execute("""INSERT OR IGNORE INTO telegram_media
                 (incident_id, run_id,generation,binding,kind,dispatch,content,created,expires,status,updated)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                  (incident_id,row["run_id"],row["generation"],auth,kind,dispatch,
                   'original' if original else 'skeleton',now,deadline,WAIT,now))


def permitted(c,r,*,check_file=True):
    """Разрешение из очереди не может быть расширено более поздней сменой настроек."""
    from incident_media import available,get,policy
    if not r or binding(c,r['generation'])!=r['binding'] or not r['binding']:
        return False
    if not allowed_source(c,r['origin'],r['mode'],'alert'):
        return False
    p=policy(c)
    if r['content']=='original' and (p['private'] or p['remote']!='original'):
        return False
    if r['kind']=='photo':
        if not p['photo']:return False
    elif (p['video']!=r['dispatch'] or p['local']=='off'
          or (p['local']=='skeleton' and r['content']=='original')):
        return False
    if not check_file:return True
    source=get(c,r['incident_id'])
    if not source or source[r['kind']+'_content']!=r['content']:
        return False
    return available(c,r['incident_id'],r['run_id'],r['generation'],r['kind'])


def cancel_media(c,kind=None,original_only=False,*,generation=None,mode=None,incident_id=None):
    """Используется в транзакции отзыва прав, в том числе в момент отвязки."""
    sql="""SELECT x.* FROM telegram_media x JOIN runs r ON x.run_id=r.id
           WHERE x.status IN (?,?,?)"""
    values=[WAIT,QUEUED,READY]
    for field,value in [('x.kind',kind),('x.content','original' if original_only else None),
                        ('x.generation',generation),('r.mode',mode),('x.incident_id',incident_id)]:
        if value is not None:
            sql+=f" AND {field}=?"
            values.append(value)
    for row in c.execute(sql,values).fetchall():
        set_state(c,row,CANCELLED,"Отозвано разрешение")


def cancel_disallowed(journal):
    c=journal.db
    with c:
        c.execute('BEGIN IMMEDIATE')
        for r in c.execute('SELECT * FROM telegram_media WHERE status IN (?,?,?)',(WAIT,QUEUED,READY)).fetchall():
            row=_load(c,r['incident_id'],r['kind'])
            if not permitted(c,row,check_file=False):
                set_state(c,r,CANCELLED,"Изменены разрешения")


def media_ready(path,incident_id,run_id,generation,kind,payload=None):
    """Вызывается из отдельного кодировщика после фиксации готовности в incident_media."""
    if kind not in ('photo','video') or not generation:return False
    with closing(connect(path)) as c,c:
        c.execute('BEGIN IMMEDIATE')
        row=_load(c,incident_id,kind)
        if not row or row['run_id']!=run_id or row['generation']!=generation or row['status']!=WAIT:
            return False
        if row['expires']<=time.time():
            set_state(c,row,EXPIRED,"Время подготовки истекло")
            return False
        if not permitted(c,row):
            set_state(c,row,CANCELLED,"Нет разрешения или материала")
            return False
        if kind=='photo':
            if not isinstance(payload,bytes) or not payload.startswith(b'\xff\xd8'):
                set_state(c,row,FAILED,"Нет снимка в момент тревоги")
                return False
            if len(payload)>MAX_PHOTO or not _remember(c,row,payload):
                set_state(c,row,FAILED,"Снимок слишком большой или очередь заполнена")
                return False
        state=READY if row['dispatch']=='request' else QUEUED
        return set_state(c,row,state)


def media_failed(path,incident_id,run_id,generation,kind,reason):
    """Запрещено переносить технические исключения, токены или пути в публичную диагностику."""
    if not generation:return False
    public="Нет снимка в момент тревоги" if kind=='photo' else "Запись недоступна"
    with closing(connect(path)) as c,c:
        c.execute('BEGIN IMMEDIATE')
        row=_load(c,incident_id,kind)
        if not row or row['run_id']!=run_id or row['generation']!=generation or row['status'] not in (WAIT,QUEUED,READY):
            return False
        return set_state(c,row,FAILED,public)


def video_problem(c,incident,generation):
    """Короткая причина отказа без содержимого, путей и идентификаторов владельца."""
    from incident_media_store import get,expired,_existing
    r=_load(c,incident,'video')
    if not r or r['generation']!=generation or r['dispatch']!='request':
        return 'Запись недоступна'
    if r['status'] in (SENT,BUSY,QUEUED):
        return 'Запись уже запрошена'
    if r['status']==UNKNOWN:
        return 'Нет подтверждения передачи. Повтора не будет'
    if r['status']==WAIT:
        return 'Запись ещё готовится'
    if r['status']==EXPIRED:
        return 'Время запроса истекло'
    if r['text_status']!=SENT or not permitted(c,r,check_file=False):
        return 'Отправка недоступна'
    local=get(c,incident)
    if not local or local['generation']!=generation or local['run_id']!=r['run_id']:
        return 'Запись недоступна'
    if local['status']=='expired' or expired(local):return 'Истёк срок хранения'
    if local['status']=='deleted':return 'Запись удалена'
    if r['status']!=READY or not permitted(c,r):return 'Запись недоступна'
    try:
        path=_existing(c,local,shadow=local['video_content']!=local['content'])
        if path.stat().st_size>MAX_VIDEO:return 'Запись слишком большая для отправки'
    except (OSError,ValueError):
        return 'Файл недоступен'
    return ''


def request_available(c,incident,generation):
    return not video_problem(c,incident,generation)


def request_video(c,incident,generation,now=None):
    """Транзакция владельца обновления. Повторный клик не создаёт ещё одну доставку."""
    if not request_available(c,incident,generation):
        return False
    when=time.time() if now is None else now
    return bool(c.execute("""UPDATE telegram_media SET status=?,expires=?,updated=?
              WHERE incident_id=? AND generation=? AND kind='video' AND dispatch='request' AND status=?""",
              (QUEUED,when+VIDEO_LIFE,when,incident,generation,READY)).rowcount)


def recover(c,generation,now=None,*,cutoff=None):
    now=time.time() if now is None else now
    before=now if cutoff is None else cutoff
    with c:
        c.execute('BEGIN IMMEDIATE')
        c.execute("""UPDATE telegram_media SET status=?,error=?,updated=?
                     WHERE status=? AND generation=?""",
                  (UNKNOWN,'Прервана фиксация ответа. Повтор исключён',now,BUSY,generation))
        c.execute("""UPDATE telegram_outages SET status=?,error=? WHERE status=? AND generation=?""",
                  (UNKNOWN,'Нет подтверждения, повтор исключён',BUSY,generation))
        # Разрешение на тестовый инцидент не переносится при новом запуске процесса.
        c.execute("""UPDATE notifications SET status=?,error=? WHERE generation=? AND
                  status=? AND expires<=? AND incident_id IN
                  (SELECT i.id FROM incidents i JOIN runs r ON r.id=i.run_id WHERE r.mode!='camera')""",
                  (CANCELLED,'Сеанс показа завершён',generation,QUEUED,before+TTL))
        # Сохранённое видео не отправляем самопроизвольно после повторного запуска.
        for r in c.execute('SELECT * FROM telegram_media WHERE generation=? AND status IN (?,?) AND created<=?',
                           (generation,WAIT,QUEUED,before)).fetchall():
            set_state(c,r,CANCELLED,"После перезапуска материал не отправляется")


def _cleanup(c,generation,now):
    expire_pending(c,generation,now)
    for pending in c.execute("""SELECT * FROM telegram_media WHERE generation=?
                                AND status IN (?,?)""",(generation,WAIT,QUEUED)).fetchall():
        r=_load(c,pending['incident_id'],pending['kind'])
        if not r or r['text_status'] not in (SENT,BUSY,QUEUED):
            set_state(c,pending,CANCELLED,"Нет подтверждённой текстовой тревоги")
        elif not permitted(c,r,check_file=r['status']!=WAIT):
            set_state(c,pending,CANCELLED,"Материал отсутствует либо доступ отозван")


def expire_pending(c,generation,now):
    with _lock:_purge(now)
    for r in c.execute("""SELECT * FROM telegram_media WHERE generation=? AND status IN (?,?)
                          AND expires<=?""",(generation,WAIT,QUEUED,now)).fetchall():
        set_state(c,r,EXPIRED,"Время отправки истекло")
    c.execute("UPDATE telegram_outages SET status=? WHERE generation=? AND status=? AND expires<=?",
              (EXPIRED,generation,QUEUED,now))


def _select(c,generation,kind,clock):
    if not c.execute("""SELECT 1 FROM telegram_media WHERE generation=? AND kind=?
                      AND status IN (?,?) LIMIT 1""",(generation,kind,WAIT,QUEUED)).fetchone():
        return None
    with c:
        c.execute('BEGIN IMMEDIATE')
        now=clock()
        _cleanup(c,generation,now)
        # Первичный текст всегда начинает свою отправку раньше снимка.
        for item in c.execute("""SELECT incident_id FROM telegram_media WHERE status=? AND
                                 generation=? AND kind=? ORDER BY created""",(QUEUED,generation,kind)).fetchall():
            r=_load(c,item['incident_id'],kind)
            if r and (r['text_status']==SENT or (kind=='photo' and r['text_status']==BUSY)):
                if not permitted(c,r):
                    set_state(c,r,CANCELLED,"Нет разрешения или материала")
                    continue
                return dict(r)
    return None


def send_media(c,generation,api,kind,clock=time.time):
    """Один кадр или один файл. Удержания блокировки SQLite при чтении файла и сети нет."""
    from incident_media import video_bytes
    r=_select(c,generation,kind,clock)
    if not r:return False
    try:
        if kind=='photo':
            photo_key=key(c,r)
            with _lock:payload=_photos.get(photo_key,(None,0))[0]
        else:
            payload=video_bytes(c,r['incident_id'],r['run_id'],generation)
    except (OSError,ValueError,RuntimeError) as exc:
        size='размер' in str(exc).casefold() or 'слишком' in str(exc).casefold()
        with c:set_state(c,r,FAILED,'Файл слишком большой' if size else 'Файл удалён, истёк или недоступен')
        return True
    if not payload or len(payload)>(MAX_PHOTO if kind=='photo' else MAX_VIDEO):
        with c:set_state(c,r,FAILED,'Файл слишком большой' if payload else 'Материал недоступен')
        return True
    with c:
        c.execute("BEGIN IMMEDIATE")
        row=_load(c,r['incident_id'],kind)
        if not row or row['status']!=QUEUED:return True
        if (not permitted(c,row) or row['generation']!=generation or row['run_id']!=r['run_id'] or
                row['text_status'] not in ((SENT,BUSY) if kind=='photo' else (SENT,))):
            set_state(c,row,CANCELLED,'Разрешение отозвано')
            return True
        if row['expires']<=clock():
            set_state(c,row,EXPIRED,'Время отправки истекло')
            return True
        cid=int(setting(c,'chat'))
        if not set_state(c,row,BUSY):return True
    title='FallGuard' if row['mode']=='camera' else 'ТЕСТ • FallGuard'
    label='Снимок при тревоге' if kind=='photo' else 'Видеозапись происшествия'
    content='только скелет' if row['content']=='skeleton' else 'исходное изображение'
    caption=f"{title}\nИнцидент № {r['incident_id']}\n{label}, {content}\nПервая тревога: {stamp(row['detected'])}"
    mid=None
    status,error=SENT,''
    try:
        # Повторный контроль обязателен после чтения с диска и перед внешним вызовом.
        if not permitted(c,row) or str(cid)!=setting(c,'chat'):
            with c:set_state(c,row,CANCELLED,'Доступ отозван до передачи',old=BUSY)
            return True
        reply=api.call('sendPhoto' if kind=='photo' else 'sendVideo',
                       chat_id=cid,caption=caption,**{kind:payload})
        mid=reply.get('message_id')
        if type(mid) is not int or mid<=0:
            mid=None
            raise BotError('unknown')
    except BotError as exc:
        status=UNKNOWN if exc.kind=='unknown' else 'Ошибка'
        error=str(exc)
    except Exception:
        status,error=UNKNOWN,str(BotError('unknown'))
    with c:set_state(c,row,status,error,mid,old=BUSY)
    return True

