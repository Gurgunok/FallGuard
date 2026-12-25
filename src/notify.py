"""Подтверждённые привязки и независимые от обработки видео потоки доставки и приёма."""
import secrets
import threading
import time

from journal import EVENTS, connect, save, setting
from telegram_api import BotError, Lease, TelegramAPI, WindowsVault, environment, identity, updates
from telegram_media import (allowed_source, binding, migrate, stamp, recipient, delivery_states,
                         enqueue_media, media_ready, media_failed, cancel_media, cancel_disallowed,
                         send_media, recover, expire_pending)
from telegram_control import handle_update, refresh_buttons, outage, send_outage, keyboard


def bind(journal, request, token, *, approved=False, use_env=False, vault=WindowsVault):
    if journal.simulation or setting(journal.db, "generation"):
        raise BotError("cancel")
    cid, uid = request.confirm(approved=approved)
    generation = secrets.token_hex(8)
    if not use_env:
        vault(generation).store(token)
    try:
        with journal.db as c:
            c.execute("BEGIN IMMEDIATE")
            if setting(c, "generation"):
                raise BotError("conflict")
            save(c, chat=cid, user=uid, bot=request.me["id"], generation=generation,
                 offset=request.offset, live=0, low_outbound=0, storage="env" if use_env else "windows")
    except Exception:
        if not use_env:
            vault(generation).remove()
        raise
    journal.resume()


def _cancel(c, generation, only_mode=None):
    query = """UPDATE notifications SET status='Отменено'
               WHERE generation=? AND status='В очереди'"""
    params = [generation]
    if only_mode:
        query += """ AND incident_id IN (SELECT i.id FROM incidents i
                    JOIN runs r ON i.run_id=r.id WHERE r.mode=?)"""
        params.append(only_mode)
    c.execute(query, params)
    cancel_media(c,generation=generation,mode=only_mode)
    if only_mode in (None,"camera"):
        c.execute("""UPDATE telegram_outages SET status='Отменено'
                     WHERE generation=? AND status='В очереди'""",(generation,))


def _expire(c, generation, now):
    c.execute("""UPDATE notifications SET status='Истекло'
               WHERE status='В очереди' AND expires<=? AND generation=?""", (now, generation))
    expire_pending(c,generation,now)


def permissions(journal, camera, demo):
    if journal.simulation or not journal.service or not setting(journal.db, "generation"):
        raise BotError("confirm")
    with journal.db as c:
        c.execute("BEGIN IMMEDIATE")
        generation = setting(c, "generation")
        if not generation:
            raise BotError("confirm")
        save(c, live=int(bool(camera)))
        if not camera:
            _cancel(c, generation, "camera")
        if not demo:
            _cancel(c, generation, "file")
            journal.demo_incident = None
        journal.demo_armed = bool(demo)


def disconnect(journal, vault=WindowsVault):
    if journal.simulation:
        raise BotError("cancel")
    journal.stop_service()
    with journal.db as c:
        c.execute("BEGIN IMMEDIATE")
        generation, storage = setting(c, "generation"), setting(c, "storage")
        if not generation:
            return
        _cancel(c, generation)
        import incident_media
        incident_media.revoke(c,generation)
        c.execute("""DELETE FROM settings WHERE key IN
                   ('generation','live','bot','user','chat','storage','offset','low_outbound')""")
    if storage == "windows":
        vault(generation).remove()


def _payload(row, chat):
    key, code = row["incident_id"], row["code"]
    title = "FallGuard" if row["mode"] == "camera" else "ТЕСТ • FallGuard"
    camera = "Камера № " + str(row["device_index"]) if row["mode"] == "camera" else "Учебная зона"
    state = "Проверка уведомлений" if code == "test" else EVENTS[code]
    # Имя файла, имя человека, изображения и координаты не входят в пакет.
    if code=="low":
        from journal_low import LOW_MESSAGE, duration_text
        text=(f"{title}\nИнцидент № {key}\n{camera}\n"
              f"Предупреждение: {stamp(row['detected'])}\n{LOW_MESSAGE}.\n"
              f"Длительность: {duration_text(row['low_ms'])}")
        return {"chat_id":int(chat),"text":text,
                "reply_markup":keyboard(row["generation"],key,row.get("mark"))}
    text = (f"{title}\nИнцидент № {key}\n{camera}\n"
            f"Первая тревога: {stamp(row['detected'])}\n")
    if code in ('inactive','recovered'):
        text+=f"Обновление: {stamp(row['created'])}\n"
    text+=f"Состояние: {state}"
    return {"chat_id": int(chat), "text": text,
            "reply_markup": keyboard(row['generation'],key,row.get('mark'))}


def _claim(c, generation, now, queue=None):
    """Единственный переход 'В очереди' -> 'Отправка' до HTTP фиксируется на диске."""
    if queue=='low' and not c.execute("""SELECT 1 FROM notifications WHERE generation=?
          AND code='low' AND status='В очереди' AND retry_at<=? LIMIT 1""",(generation,now)).fetchone():
        return None
    with c:
        c.execute("BEGIN IMMEDIATE")
        if setting(c, "generation") != generation or not generation:
            return None
        _expire(c, generation, now)
        row = c.execute("""
            SELECT n.*,i.created detected,i.mark,r.mode,r.origin,cam.device_index,l.low_ms
            FROM notifications n JOIN incidents i ON i.id=n.incident_id
            JOIN runs r ON r.id=i.run_id LEFT JOIN cameras cam ON cam.id=r.camera_id
            LEFT JOIN low_episodes l ON l.incident_id=i.id
            WHERE n.status='В очереди' AND n.generation=? AND n.channel='telegram'
            AND (? IS NULL OR (n.code='low')=?)
            AND n.retry_at<=? AND NOT EXISTS (
                SELECT 1 FROM notifications prev WHERE prev.incident_id=n.incident_id
                AND prev.id<n.id AND prev.status IN ('В очереди','Отправка')
                AND NOT (prev.code='low' AND n.code!='low'))
            ORDER BY CASE WHEN n.code='alert' THEN 0 ELSE 1 END,n.id LIMIT 1
        """, (generation,queue,int(queue=='low'),now)).fetchone()
        if not row:
            return None
        if not binding(c,generation) or not allowed_source(c,row["origin"],row["mode"],row["code"],row["incident_id"]):
            c.execute("UPDATE notifications SET status='Отменено' WHERE id=?",(row['id'],))
            return None
        if row["code"] in ("inactive", "recovered") and not c.execute(
                "SELECT 1 FROM notifications WHERE incident_id=? AND code='alert' AND status='Принято API'",
                (row["incident_id"],)).fetchone():
            c.execute("UPDATE notifications SET status='Отменено',error=? WHERE id=?",
                      ("Первичная тревога не подтверждена сервером", row["id"]))
            return None
        c.execute("UPDATE notifications SET status='Отправка', attempts=attempts+1 WHERE id=?", (row["id"],))
        return dict(row, chat=setting(c, "chat"), binding=binding(c,generation))


def send_one(c, generation, api, clock=time.time, *,queue=None):
    row = _claim(c, generation, clock(),queue)
    if not row:
        return False
    msg, error, status, due = None, "", "Принято API", clock()
    try:
        if (row['binding']!=binding(c,generation)
            or not allowed_source(c,row['origin'],row['mode'],row['code'],row['incident_id'])):
            with c:
                c.execute("UPDATE notifications SET status='Отменено' WHERE id=?",(row['id'],))
            return True
        answer = api.call("sendMessage", **_payload(row, row["chat"]))
        msg = answer.get("message_id")
        if type(msg) is not int or msg <= 0:
            msg = None
            raise BotError("unknown")
    except BotError as ex:
        error = str(ex)
        status = "Нет ответа API" if ex.kind == "unknown" else "Ошибка"
        if ex.kind in ("limit", "network") and row["attempts"] < 2 and row["mode"] == "camera":
            due = clock() + max(ex.retry_after, 2 ** (row["attempts"] + 1))
            status = "В очереди" if due < row["expires"] else "Истекло"
    except Exception:
        status, error = "Нет ответа API", str(BotError("unknown"))
    with c:
        c.execute("BEGIN IMMEDIATE")
        if status == "В очереди" and (binding(c,generation)!=row["binding"] or
                not allowed_source(c,row["origin"],row["mode"],row["code"],row["incident_id"])):
            status = "Отменено"
        c.execute("""UPDATE notifications SET status=?,message_id=?,error=?,retry_at=?
                    WHERE id=? AND status='Отправка'""", (status, msg, error, due, row["id"]))
    return True


class Dispatcher:
    """Сетевые вызовы выполняются вне интерфейса и вне транзакций SQLite."""
    def __init__(self, path, client=None, vault=WindowsVault):
        self.path = path
        self.client = client
        self.vault = vault
        self.done = threading.Event()
        self.pending = threading.Event()
        self.started_at = time.time()
        self.satellites = []
        self.seen = {}
        self.ready = False
        self.status = "Подключение"
        self.worker = threading.Thread(target=self._serve, daemon=True, name="FallGuard-send")

    def start(self):
        self.worker.start()

    def stop(self):
        self.done.set()
        self.pending.set()
        self.ready = False

    def wake(self):
        self.pending.set()

    def _open(self, c):
        self.generation = setting(c, "generation")
        if not self.generation or self.done.is_set():
            raise BotError("cancel")
        if self.client is None:
            if setting(c, "storage") == "env":
                token, chat = environment()
                if chat is not None and str(chat) != setting(c, "chat"):
                    raise BotError("environment")
            else:
                token = self.vault(self.generation).load()
            self.client = TelegramAPI(token)
        me = identity(self.client)
        if str(me["id"]) != setting(c, "bot"):
            raise BotError("token")
        return Lease(me["id"])

    def _serve(self):
        c = connect(self.path)
        lease, poll = None, None
        try:
            while not self.done.is_set():
                try:
                    lease = self._open(c)
                    break
                except BotError as ex:
                    if ex.kind not in ("network", "limit"):
                        raise
                    self.status = str(ex)
                    for _ in range(max(5, ex.retry_after)):
                        if self.done.wait(1):
                            return
                        if setting(c, "generation") != self.generation:
                            return
                        with c:
                            _expire(c, self.generation, time.time())
            if self.done.is_set():
                return
            with c:
                c.execute("""UPDATE notifications SET status='Нет ответа API',error=?
                            WHERE generation=? AND status='Отправка'""",
                          ("Прервано до фиксации ответа. Автоматический повтор исключён.", self.generation))
            recover(c,self.generation,cutoff=self.started_at)
            self.ready = True
            for name in ('photo','video','control','low'):
                thread=threading.Thread(target=self._separate,args=(name,),daemon=True,name='FallGuard-'+name)
                self.satellites.append(thread)
                thread.start()
            poll = threading.Thread(target=self._poll, daemon=True, name="FallGuard-poll")
            poll.start()
            while not self.done.is_set():
                if setting(c, "generation") != self.generation:
                    break
                if not send_one(c, self.generation, self.client,queue='primary'):
                    self.pending.wait(0.25)
                    self.pending.clear()
        except BotError as ex:
            self.status = str(ex)
        except Exception:
            self.status = "Ошибка службы Telegram. Проверьте настройки."
        finally:
            self.stop()
            if poll:
                poll.join()
            for thread in self.satellites:
                thread.join()
            if lease:
                lease.close()
            c.close()

    def _separate(self,kind):
        """Сетевое ожидание фото и MP4 не занимает поток тревог или опрос обновлений."""
        c=connect(self.path)
        try:
            while not self.done.is_set() and setting(c,'generation')==self.generation:
                try:
                    if kind=='low':
                        # Медленный ответ на предупреждение не занимает поток тревог о падении.
                        send_one(c,self.generation,self.client,queue='low')
                    elif kind=='control':
                        if not send_outage(c,self.generation,self.client):
                            refresh_buttons(c,self.generation,self.client,self.seen)
                    else:
                        send_media(c,self.generation,self.client,kind)
                except BotError as exc:
                    self.done.wait(max(1,exc.retry_after))
                except Exception:
                    # При сбое периферийного канала не прерывать текстовую доставку.
                    self.done.wait(1)
                self.done.wait(.4 if kind=='control' else .12)
        finally:
            c.close()

    def _poll(self):
        c = connect(self.path)
        try:
            while not self.done.is_set() and setting(c, "generation") == self.generation:
                try:
                    items = updates(self.client, int(setting(c, "offset", "0")))
                    self.ready = True
                    for item in items:
                        if self.done.is_set():
                            return
                        handle_update(c, self.generation, item,api=self.client)
                except BotError as ex:
                    self.ready = False
                    self.status = str(ex)
                    if ex.kind in ("conflict", "token", "webhook"):
                        return
                    self.done.wait(max(4, ex.retry_after))
        except Exception:
            self.status = "Ошибка получения ответов. Проверьте настройки Telegram."
        finally:
            c.close()
            self.stop()
