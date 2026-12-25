"""Схема локального хранения, разрешения и доступ к завершённым фрагментам."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid
import weakref

import incident_media_codec as codec

READY = ("ready","partial")
ACTIVE = ("collecting","encoding")
VIDEO_LIMIT = 48_000_000
_RECORDERS = weakref.WeakValueDictionary()
STATUS = {
    "off":"Запись выключена", "collecting":"Идёт запись", "encoding":"Подготовка видео",
    "ready":"Запись готова", "partial":"Неполная запись", "error":"Запись недоступна",
    "cancelled":"Сохранение отменено", "missing":"Файл отсутствует",
    "deleted":"Запись удалена", "expired":"Срок хранения истёк",
}
PHOTOS = {"off":"Снимок выключен","pending":"Обработка снимка","ready":"Снимок подготовлен",
          "error":"Снимок недоступен","cancelled":"Снимок отменён"}
MODES = ("off","skeleton","original")
RETENTION = (0,1,7,30,90)


def connection(db):
    return db if isinstance(db,sqlite3.Connection) else db.db


def db_path(c):
    name = next((r[2] for r in c.execute("PRAGMA database_list") if r[1]=="main"),None)
    return Path(name).resolve() if name else None


def setting(c,key,default=""):
    row=c.execute("SELECT value FROM settings WHERE key=?",(key,)).fetchone()
    return row[0] if row else default


def save(c,**values):
    c.executemany("INSERT INTO settings(key,value) VALUES (?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  [(k,str(v)) for k,v in values.items()])


def migrate(c):
    """Вызывается внутри миграции Journal, без промежуточного COMMIT."""
    c.execute("""CREATE TABLE IF NOT EXISTS incident_media (
        incident_id INTEGER PRIMARY KEY REFERENCES incidents(id),
        run_id INTEGER NOT NULL REFERENCES runs(id),
        generation TEXT NOT NULL DEFAULT '', t0_ms INTEGER NOT NULL CHECK(t0_ms>=0),
        created_at REAL NOT NULL, expires_at REAL, storage_key TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL CHECK(status IN ('off','collecting','encoding','ready','partial',
            'error','cancelled','missing','deleted','expired')),
        content TEXT NOT NULL CHECK(content IN ('off','skeleton','original')),
        reason TEXT NOT NULL DEFAULT '', relative_path TEXT NOT NULL DEFAULT '',
        file_sha256 TEXT NOT NULL DEFAULT '', shadow_path TEXT NOT NULL DEFAULT '',
        shadow_sha256 TEXT NOT NULL DEFAULT '', duration_ms INTEGER NOT NULL DEFAULT 0,
        first_ms INTEGER, last_ms INTEGER, trigger_ms INTEGER NOT NULL DEFAULT 0,
        frame_count INTEGER NOT NULL DEFAULT 0,
        photo_content TEXT NOT NULL DEFAULT 'off', photo_status TEXT NOT NULL DEFAULT 'off',
        photo_reason TEXT NOT NULL DEFAULT '', photo_revoked INTEGER NOT NULL DEFAULT 0,
        video_content TEXT NOT NULL DEFAULT 'off', video_mode TEXT NOT NULL DEFAULT 'off',
        video_revoked INTEGER NOT NULL DEFAULT 0)""")
    c.execute("""CREATE INDEX IF NOT EXISTS ix_media_expiry ON incident_media(expires_at,status)""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS incident_media_anchor BEFORE INSERT ON incident_media
        WHEN NOT EXISTS (SELECT 1 FROM incidents WHERE id=NEW.incident_id
                         AND run_id=NEW.run_id AND first_ms=NEW.t0_ms)
        BEGIN SELECT RAISE(ABORT,'Неверная привязка фрагмента'); END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS incident_media_immutable
        BEFORE UPDATE OF incident_id,run_id,t0_ms,generation,storage_key ON incident_media
        BEGIN SELECT RAISE(ABORT,'Нельзя переназначить фрагмент'); END""")
    if not setting(c,"media_store"):
        save(c,media_store=uuid.uuid4().hex)


@contextmanager
def transaction(c):
    if c.in_transaction:
        yield c
    else:
        with c:
            c.execute("BEGIN IMMEDIATE")
            yield c


def get(c,key):
    cur = c.execute("SELECT * FROM incident_media WHERE incident_id=?",(int(key),))
    data = cur.fetchone()
    return dict(zip((x[0] for x in cur.description),data)) if data else None


def policy(db):
    c=connection(db)
    values = dict(c.execute("SELECT key,value FROM settings WHERE key LIKE 'media_%'"))
    private = values.get("media_private")!="0"
    local = values.get("media_local","off")
    remote = values.get("media_remote","skeleton")
    days = values.get("media_retention","7")
    video = values.get("media_video","off")
    if local not in MODES:
        local="off"
    if local=="original" and (private or values.get("media_consent_local")!="1"):
        local="skeleton"
    if remote!="original" or private or values.get("media_consent_remote")!="1":
        remote="skeleton"
    if local=="off" or video not in ("request","auto"):
        video="off"
    return dict(private=private,local=local,retention=int(days) if days in map(str,RETENTION) else 7,
                remote=remote,photo=values.get("media_photo")=="1",video=video)


def revoke(c,generation):
    """Отвязка получателя. Уже сохранённый локальный ролик остаётся у владельца."""
    if not generation:
        return
    c.execute("""UPDATE incident_media SET photo_revoked=1,video_revoked=1,
                 photo_status=CASE WHEN photo_status='pending' THEN 'cancelled' ELSE photo_status END
                 WHERE generation=?""",(generation,))
    if setting(c,"generation") in ("",generation):
        save(c,media_photo=0,media_video="off",media_remote="skeleton",media_consent_remote=0)
    if _has_delivery(c):
        from notify import cancel_media
        cancel_media(c,generation=generation)
    manager=_RECORDERS.get(id(c))
    if manager is not None:
        manager.cancel_remote(generation)


def _has_delivery(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='telegram_media'").fetchone()


def _cancel_remote(c,kind):
    if kind=="photo":
        c.execute("""UPDATE incident_media SET photo_revoked=1,
            photo_status=CASE WHEN photo_status='pending' THEN 'cancelled' ELSE photo_status END
            WHERE photo_content!='off' AND photo_revoked=0""")
    else:
        c.execute("UPDATE incident_media SET video_revoked=1 WHERE video_content!='off' AND video_revoked=0")
    if _has_delivery(c):
        from notify import cancel_media
        cancel_media(c,kind)


def configure(db, *, consent_local=False, consent_remote=False, **changes):
    c = connection(db)
    old = policy(c)
    if changes.keys() - old.keys():
        raise ValueError("Неизвестный параметр сохранения")
    new = {**old, **changes}
    if (new["local"] not in MODES or new["remote"] not in ("skeleton","original")
        or new["video"] not in ("off","request","auto")
        or type(new["private"]) is not bool or type(new["photo"]) is not bool
        or type(new["retention"]) is not int or new["retention"] not in RETENTION):
        raise ValueError("Проверьте параметры записи и срок хранения")
    for name, consent in (("local",consent_local),("remote",consent_remote)):
        if new[name]=="original":
            if new["private"]:
                if old[name]!="original" and name in changes:
                    raise ValueError("В режиме приватности доступны только скелет или отключение")
                new[name]="skeleton"
            elif old[name]!="original" and consent is not True:
                raise ValueError("Сначала отдельно подтвердите согласие на исходное изображение")
    if new["local"]=="off":
        if changes.get("video","off")!="off" and old["local"]=="off":
            raise ValueError("Чтобы передать видео, сначала включите локальное сохранение")
        new["video"]="off"
    manager = getattr(db,"media",None) or _RECORDERS.get(id(c))
    local_changed = old["local"]!=new["local"]
    remote_changed = old["remote"]!=new["remote"]
    cancel_photo = remote_changed or old["photo"]!=new["photo"]
    cancel_video = remote_changed or local_changed or old["video"]!=new["video"]
    with transaction(c):
        save(c, media_private=int(new["private"]),media_local=new["local"],
             media_retention=new["retention"],media_remote=new["remote"],
             media_video=new["video"],media_photo=int(new["photo"]),
             media_consent_local=int(new["local"]=="original"),
             media_consent_remote=int(new["remote"]=="original"))
        if local_changed:
            c.execute("""UPDATE incident_media SET status='cancelled',reason='Изменены разрешения записи'
                        WHERE status IN ('collecting','encoding')""")
        if cancel_photo:
            _cancel_remote(c,"photo")
        if cancel_video:
            _cancel_remote(c,"video")
        if old["retention"]!=new["retention"]:
            c.execute("""UPDATE incident_media SET expires_at=CASE WHEN ?=0 THEN NULL
                         ELSE created_at+?*86400 END
                         WHERE status IN ('ready','partial','collecting','encoding')""",
                      (new["retention"],new["retention"]))
    if manager is not None:
        manager.changed(new,local_changed,cancel_photo)
    if old["retention"] != new["retention"] and not getattr(db,"simulation",False):
        cleanup(c)
    return policy(c)


def _checked_dir(c, create=False):
    dbfile = db_path(c)
    token = setting(c,"media_store")
    if not dbfile or not re.fullmatch("[0-9a-f]{32}",token):
        raise ValueError("Для сохранения нужна постоянная база журнала")
    project=Path(__file__).resolve().parents[1]
    if any(dbfile.is_relative_to(project / name) for name in ("input","delivery",".git","logs")):
        raise ValueError("Для локального журнала выберите отдельную папку данных")
    root = dbfile.parent
    for child in ("incident_media",token):
        root = root/child
        if root.is_symlink() or (hasattr(root,"is_junction") and root.is_junction()):
            raise ValueError("Ссылка на каталог хранения недопустима")
        if create:
            root.mkdir(mode=0o700,exist_ok=True)
        if root.resolve() != root:
            raise ValueError("Небезопасный путь к локальным материалам")
    return root


def managed_path(c,row,*,shadow=False,temp=False,create=False):
    token = row["storage_key"]
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Повреждён идентификатор записи")
    name = f"clip_{row['incident_id']}_{token}" + ("_safe" if shadow else "")
    name += ".part.mp4" if temp else ".mp4"
    path = _checked_dir(c,create)/name
    if path.is_symlink() or path.resolve()!=path:
        raise ValueError("Недопустимая ссылка на файл")
    if path.exists():
        attributes = path.stat()
        if not stat.S_ISREG(attributes.st_mode) or attributes.st_nlink!=1:
            raise ValueError("Недопустимый тип файла")
    return path


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def _existing(c,row,shadow=False,verify=False):
    path = managed_path(c,row,shadow=shadow)
    ref = row["shadow_path" if shadow else "relative_path"]
    expected = row["shadow_sha256" if shadow else "file_sha256"]
    if ref != path.name or not expected or not path.is_file():
        raise ValueError("Файл записи не найден")
    if verify and digest(path)!=expected:
        raise ValueError("Контрольная сумма записи не совпадает")
    return path


def expired(row, now=None):
    return row["expires_at"] is not None and row["expires_at"] <= (time.time() if now is None else now)


def _erase(c,row,state):
    try:
        verified = []
        for shadow in (False,True):
            ref = row["shadow_path" if shadow else "relative_path"]
            if not ref:
                continue
            path = managed_path(c,row,shadow=shadow)
            if ref!=path.name:
                raise ValueError("Файл вне каталога записи")
            if path.exists():
                verified.append(_existing(c,row,shadow,verify=True))
        for path in verified:
            path.unlink()
    except (ValueError,OSError) as exc:
        raise ValueError("Не удалось удалить запись. Закройте просмотр и проверьте целостность файла.") from exc
    c.execute("""UPDATE incident_media SET status=?,reason='',relative_path='',shadow_path='',
                file_sha256='',shadow_sha256='',photo_revoked=1,video_revoked=1,
                photo_status=CASE WHEN photo_status='pending' THEN 'cancelled' ELSE photo_status END
                WHERE incident_id=?""",(state,row["incident_id"]))
    if _has_delivery(c):
        from notify import cancel_media
        cancel_media(c,incident_id=row["incident_id"])


def cleanup(db,now=None):
    if getattr(db,"simulation",False):
        return 0
    c = connection(db)
    when = time.time() if now is None else now
    count = 0
    keys = c.execute("""SELECT incident_id FROM incident_media WHERE expires_at<=?
                        AND status IN ('ready','partial','collecting','encoding')""",(when,)).fetchall()
    for (key,) in keys:
        with transaction(c):
            row = get(c,key)
            if row and expired(row,when) and row["status"] in READY+ACTIVE:
                try:
                    _erase(c,row,"expired")
                    count += 1
                except ValueError:
                    # Отказ в доступе действует немедленно, удаление будет повторено.
                    c.execute("UPDATE incident_media SET reason='Удаление отложено',video_revoked=1 "
                              "WHERE incident_id=?",(key,))
    return count


def delete(db,key,*,confirmed=False):
    if confirmed is not True:
        raise ValueError("Подтвердите удаление записи происшествия")
    c = connection(db)
    with transaction(c):
        row = get(c,key)
        if not row:
            raise ValueError("У происшествия нет записи")
        _erase(c,row,"deleted")
    manager = getattr(db,"media",None) or _RECORDERS.get(id(c))
    if manager is not None:
        manager.cancel(int(key))
    return info(db,key)


def info(db,key):
    c = connection(db)
    r = get(c,key)
    data = dict(status="off",label=STATUS["off"],reason="",available=False,
                duration_ms=0,trigger_ms=0,content="off",can_delete=False,
                photo_status=PHOTOS["off"],remote_status="Видео выключено")
    if not r:
        return data
    state,reason = r["status"],r["reason"]
    allowed = False
    if state in READY+ACTIVE and expired(r):
        state="expired"
    if state in READY:
        p=policy(c)
        if r["content"]=="original" and (p["private"] or p["local"]!="original"):
            reason="Исходная запись скрыта текущими настройками приватности"
        else:
            try:
                _existing(c,r)
                allowed=True
            except (ValueError,OSError):
                state="missing"
                reason="Проверьте наличие файла в хранилище"
    data.update(status=state,label=STATUS[state],reason=reason,available=allowed,
                content=r["content"],duration_ms=r["duration_ms"],trigger_ms=r["trigger_ms"],
                can_delete=state in READY+ACTIVE or bool(r["relative_path"]),
                photo_status=PHOTOS.get(r["photo_status"],PHOTOS["off"]),
                remote_status="Передача отменена" if r["video_revoked"] else
                {"off":"Видео выключено","auto":"После обработки","request":"По запросу"}[r["video_mode"]])
    return data


def playback_path(db,key):
    c = connection(db)
    state = info(c,key)
    if not state["available"]:
        raise ValueError(state["reason"] or state["label"])
    return _existing(c,get(c,key),verify=True)


def thumbnail(db,key):
    try:
        path = playback_path(db,key)
        result = codec.thumbnail(path,get(connection(db),key)["trigger_ms"])
        return result if info(db,key)["available"] else None
    except Exception:
        return None


def binding(c,key,run_id,generation):
    if not generation or setting(c,"generation")!=generation:
        return False
    match = c.execute("""SELECT r.origin,r.mode FROM incidents i JOIN runs r ON r.id=i.run_id
            JOIN notifications n ON n.incident_id=i.id
            WHERE i.id=? AND i.run_id=? AND n.generation=? AND n.channel='telegram'
            AND n.code='alert' AND n.status NOT IN ('Отменено','Истекло','Ошибка')""",
            (key,run_id,generation)).fetchone()
    if not match:
        return False
    origin, mode = match
    return ((mode=="camera" and origin=="camera" and setting(c,"live")=="1")
            or (mode=="file" and origin in ("upload","demo")))


def available(c,incident_id,run_id,generation,kind):
    c = connection(c)
    row = get(c,incident_id)
    if not row or row["run_id"]!=run_id or row["generation"]!=generation or kind not in ("photo","video"):
        return False
    if row[kind+"_revoked"] or expired(row) or not binding(c,incident_id,run_id,generation):
        return False
    p = policy(c)
    requested = row[kind+"_content"]
    if requested not in ("skeleton","original"):
        return False
    if requested=="original" and (p["private"] or p["remote"]!="original"):
        return False
    if kind=="photo":
        return p["photo"] and row["photo_status"]=="ready"
    if (p["local"]=="off" or p["video"]=="off" or p["video"]!=row["video_mode"]
        or row["status"] not in READY or expired(row)
        or (requested=="original" and p["local"]!="original")):
        return False
    try:
        _existing(c,row,shadow=requested!=row["content"])
        return True
    except (ValueError,OSError):
        return False


def video_bytes(c,incident_id,run_id,generation):
    c = connection(c)
    def check():
        if not available(c,incident_id,run_id,generation,"video"):
            raise ValueError("Фрагмент не готов, срок истёк или доступ закрыт")
    check()
    r=get(c,incident_id)
    shadow=r["video_content"]!=r["content"]
    path=_existing(c,r,shadow)
    if path.stat().st_size>VIDEO_LIMIT:
        raise ValueError("Запись слишком велика для отправки")
    with path.open("rb") as f:
        data=f.read(VIDEO_LIMIT+1)
    if len(data)>VIDEO_LIMIT or hashlib.sha256(data).hexdigest()!=r["shadow_sha256" if shadow else "file_sha256"]:
        raise ValueError("Не прошла проверка видео")
    check()
    return data
