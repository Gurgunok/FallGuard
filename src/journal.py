"""Локальный журнал FallGuard. Транзакционная миграция, история и очередь уведомлений."""
import csv
import json
import math
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace


DEFAULT_DB = Path(__file__).resolve().parents[1] / "var" / "events.sqlite3"
EVENTS = {"alert": "Возможное падение", "low": "Длительная низкая поза", "inactive": "Нет движения",
          "recovered": "Восстановление"}
MARKS = {"ack": "Принято", "false": "Ложная тревога", "resolved": "Помощь оказана"}
DIRECTORIES = ("monitored_persons", "responsible_contacts", "cameras")
ORIGINS = {"camera": "Веб-камера", "upload": "Загруженное видео", "demo": "Демонстрация",
           "test": "Тест", "synthetic": "Симуляция", "legacy": "Архив без указания источника"}
ANNOTATIONS = {"confirmed": "Подтверждённое падение", "false": "Ложная тревога",
               "missed": "Пропущенное падение", "lying": "Намеренное положение лёжа",
               "sitting": "Сидение", "kneeling": "Положение на коленях",
               "tracking": "Ошибка отслеживания", "other": "Другое движение"}
REVIEWS = {"pending": "Требует проверки", "accepted": "Проверено", "rejected": "Отклонено"}
SCHEMA_REVISION = "4"
TTL = 90


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def connect(path):
    c = sqlite3.connect(path, timeout=3)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def setting(c, key, fallback=""):
    row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else fallback


def save(c, **values):
    c.executemany("INSERT INTO settings(key,value) VALUES (?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  [(k, str(v)) for k, v in values.items()])


def _base_schema(c):
    """И у исходной версии, и у пустой базы user_version равен нулю."""
    with c:
        c.execute("BEGIN IMMEDIATE")
        ver = c.execute("PRAGMA user_version").fetchone()[0]
        if ver == 3:
            return
        if ver not in (0, 1):
            raise ValueError("Неизвестная версия журнала. Укажите другую базу.")
        # executescript сделал бы промежуточный COMMIT. Все изменения должны быть атомарны.
        schema = """
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL, started TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES runs(id),
            local_id INTEGER NOT NULL, first_ms INTEGER NOT NULL,
            last_ms INTEGER NOT NULL, state TEXT NOT NULL,
            mark TEXT, created TEXT NOT NULL,
            UNIQUE(run_id,local_id)
        );
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES incidents(id),
            code TEXT NOT NULL, video_ms INTEGER,
            created TEXT NOT NULL
        );
        CREATE TABLE responsible_contacts (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, note TEXT NOT NULL
        );
        CREATE TABLE monitored_persons (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, note TEXT NOT NULL,
            contact_id INTEGER REFERENCES responsible_contacts(id)
        );
        CREATE TABLE cameras (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, note TEXT NOT NULL,
            device_index INTEGER UNIQUE CHECK(device_index>=0),
            person_id INTEGER REFERENCES monitored_persons(id)
        );
        CREATE TABLE settings (
            key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL
        );
        ALTER TABLE runs ADD COLUMN camera_id INTEGER REFERENCES cameras(id);
        ALTER TABLE runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'file'
            CHECK(mode IN ('file','camera','test'));
        ALTER TABLE history ADD COLUMN origin TEXT NOT NULL DEFAULT 'local'
            CHECK(origin IN ('local','telegram'));
        ALTER TABLE history ADD COLUMN request_key TEXT;
        CREATE UNIQUE INDEX uq_history_callback ON history(request_key);
        CREATE INDEX ix_history_incident ON history(incident_id,id);
        CREATE INDEX ix_incidents_created ON incidents(created);
        CREATE TABLE notifications (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES incidents(id),
            code TEXT NOT NULL CHECK(code IN ('alert','inactive','recovered','test','low')),
            channel TEXT NOT NULL CHECK(channel IN ('mock','telegram')),
            generation TEXT NOT NULL, created TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('Имитация','В очереди','Отправка',
                'Принято API','Ошибка','Истекло','Нет ответа API','Отменено')),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
            retry_at REAL NOT NULL, expires REAL NOT NULL,
            message_id INTEGER, error TEXT NOT NULL DEFAULT '',
            UNIQUE(incident_id,code)
        );
        CREATE INDEX ix_notify_due ON notifications(generation,status,retry_at);
        INSERT INTO responsible_contacts VALUES (1,'Дежурный А','Демонстрационная запись');
        INSERT INTO monitored_persons VALUES (1,'Участник А','Демонстрационная запись',1);
        INSERT INTO cameras VALUES (1,'Камера № 0','Пример конфигурации, доступ не проверен',0,1);
        PRAGMA user_version=3
        """
        for sql in schema.split(";"):
            if sql.strip():
                c.execute(sql)
        if c.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Нарушена целостность исходного журнала. Миграция отменена.")


def _migrate(c):
    """user_version=3 описывает базовый формат V3. Расширения отмечаются в settings."""
    _base_schema(c)
    with c:
        c.execute("BEGIN IMMEDIATE")
        revision = setting(c, "storage_revision")
        if revision == SCHEMA_REVISION:
            return
        if revision:
            raise ValueError("Неподдерживаемая редакция схемы журнала")
        for sql in (
            """ALTER TABLE runs ADD COLUMN origin TEXT NOT NULL DEFAULT 'legacy'
               CHECK(origin IN ('camera','upload','demo','test','synthetic','legacy'))""",
            "ALTER TABLE runs ADD COLUMN media_id TEXT",
            "UPDATE runs SET origin='test' WHERE mode='test'",
            """CREATE UNIQUE INDEX uq_file_runs ON runs(origin,media_id) WHERE media_id IS NOT NULL""",
            "CREATE INDEX ix_run_origin ON runs(origin,id)",
            """CREATE TABLE run_metrics (
                run_id INTEGER PRIMARY KEY REFERENCES runs(id),
                duration_ms INTEGER NOT NULL CHECK(duration_ms>=0),
                frames INTEGER NOT NULL CHECK(frames>=0),
                known INTEGER NOT NULL CHECK(known>=0 AND known<=frames),
                fps REAL CHECK(fps>0),
                updated TEXT NOT NULL
            )""",
            """CREATE TABLE annotations (
                id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id),
                incident_id INTEGER REFERENCES incidents(id), ms INTEGER NOT NULL CHECK(ms>=0),
                label TEXT NOT NULL CHECK(label IN
                    ('confirmed','false','missed','lying','sitting','kneeling','tracking','other')),
                note TEXT NOT NULL DEFAULT '' CHECK(length(note)<=500),
                revision INTEGER NOT NULL CHECK(revision>0),
                review TEXT NOT NULL CHECK(review IN ('pending','accepted','rejected')),
                created TEXT NOT NULL,
                UNIQUE(run_id,ms,revision)
            )""",
            "CREATE INDEX ix_annotations_incident ON annotations(incident_id)",
            """CREATE TRIGGER annotation_in_run BEFORE INSERT ON annotations
               WHEN NEW.incident_id IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM incidents WHERE id=NEW.incident_id AND run_id=NEW.run_id)
               BEGIN SELECT RAISE(ABORT,'Разметка относится к другому сеансу'); END""",
        ):
            c.execute(sql)
        if c.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Ошибка проверки внешних ключей. Изменения отменены.")
        save(c, storage_revision=SCHEMA_REVISION)


def apply_mark(c, key, code, request_key=None):
    """Вызывается внутри транзакции. Оператор может уточнить локальную отметку."""
    if code not in MARKS:
        raise ValueError("Неизвестная отметка оператора")
    row = c.execute("SELECT mark FROM incidents WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("Инцидент не найден")
    if row["mark"] == code:
        return False
    if request_key is not None:
        if row["mark"] in ("resolved", "false"):
            return False
        if c.execute("SELECT 1 FROM history WHERE request_key=?", (request_key,)).fetchone():
            return False
    c.execute("UPDATE incidents SET mark=? WHERE id=?", (code, key))
    c.execute("INSERT INTO history(incident_id,code,created,origin,request_key) VALUES (?,?,?,?,?)",
              (key, code, _now(), "telegram" if request_key is not None else "local", request_key))
    return True


def _extend42(c):
    """Аддитивная миграция. Служебные таблицы адресата и решения V4 не заменяются."""
    import camera_health, incident_media, notify, reasons, journal_low
    with c:
        c.execute('BEGIN IMMEDIATE')
        camera_health.migrate(c)
        reasons.migrate(c)
        incident_media.migrate(c)
        notify.migrate(c)
        journal_low.migrate(c)
        if c.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('Нарушена целостность ссылок в журнале.')
        save(c, extension_revision='4.2')


def _safe_cell(text):
    text = str(text)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


class Journal:
    """Номер инцидента детектора уникален в пределах одного запуска."""

    def __init__(self, path=DEFAULT_DB, simulation=False, *, media_startup=True):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = connect(path)
        self.simulation = simulation
        self.service = None
        self.demo_armed = False
        self.demo_incident = None
        self.low_demo = False
        try:
            _migrate(self.db)
            _extend42(self.db)
            from incident_media import Recorder
            self.media_owner=None
            self.previous_run=False
            self.media=Recorder(self,startup=media_startup and not self.simulation)
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        if not self.simulation and setting(self.db, "generation"):
            self.resume()
        return self

    def resume(self):
        if not self.simulation and not self.service and setting(self.db, "generation"):
            from notify import Dispatcher
            self.service = Dispatcher(self.path)
            self.service.start()

    def __exit__(self, *exc):
        self.close()

    def stop_service(self):
        if self.service:
            self.service.stop()
            self.service = None
        self.demo_armed = False
        self.demo_incident = None

    def close(self):
        self.media.close()
        self.stop_service()
        self.db.close()

    def delivery_mode(self, origin):
        if self.simulation or not self.service:
            return "Имитация"
        if origin=="camera":
            return "Тревоги камеры включены" if setting(self.db,"live")=="1" else "Тревоги камеры выключены"
        if origin in ("upload","demo"):
            return "Тест по видео разрешён" if self.demo_armed else "По видео отправка выключена"
        return "Только локальная проверка"

    def why(self,key):
        from journal_low import why
        return why(self.db,key)

    def low_options(self):
        from journal_low import options
        return options(self)

    def configure_low(self,seconds=30,demo=False,outbound=False):
        from journal_low import configure
        return configure(self,seconds,demo,outbound)

    def service_status(self):
        if self.simulation or not self.service:
            return "Имитация"
        if not self.service.ready:
            return self.service.status
        if self.demo_armed:
            return "Тест по видео разрешён"
        return "Тревоги камеры включены" if setting(self.db, "live") == "1" else "Только тест по запросу"

    def start(self, source, camera_index=None, *, origin=None, media_id=None):
        """Для записи повторный показ не создаёт ещё один поток инцидентов."""
        self.previous_run=False
        origin = origin or ("camera" if camera_index is not None else "upload")
        if origin not in ORIGINS or origin == "legacy":
            raise ValueError("Неизвестный тип источника")
        if origin == "camera" and camera_index is None:
            raise ValueError("Для камеры требуется номер устройства")
        if camera_index is not None and origin not in ("camera", "test"):
            raise ValueError("Индекс устройства недопустим для этого источника")
        if self.simulation and origin == "camera":
            origin = "test"
        if media_id is not None:
            if camera_index is not None or not re.fullmatch(r"[a-f0-9]{64}", media_id):
                raise ValueError("Некорректный отпечаток видеозаписи")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if media_id is not None:
                row = self.db.execute("SELECT id FROM runs WHERE origin=? AND media_id=?",
                                      (origin, media_id)).fetchone()
                if row:
                    self.previous_run=True
                    return row[0]
            camera = None
            if camera_index is not None:
                if not isinstance(camera_index, int) or camera_index < 0:
                    raise ValueError("Нужен неотрицательный номер камеры")
                self.db.execute("""INSERT INTO cameras(name,note,device_index)
                    VALUES (?,?,?) ON CONFLICT(device_index) DO NOTHING""",
                    (f"Камера № {camera_index}", "Индекс выбран локально", camera_index))
                camera = self.db.execute("SELECT id FROM cameras WHERE device_index=?",
                                         (camera_index,)).fetchone()[0]
            mode = "camera" if camera else "file"
            return self.db.execute("""INSERT INTO runs(source,started,camera_id,mode,origin,media_id)
                                   VALUES (?,?,?,?,?,?)""",
                                   (Path(source).name, _now(), camera, mode, origin, media_id)).lastrowid

    def _enqueue(self, key, code, mode):
        # Решение об отправке фиксируется в момент события. Старая имитация не уйдёт в сеть.
        generation = setting(self.db, "generation")
        send = False
        if code=="low":
            from telegram_media import low_allowed
            if not low_allowed(self.db,key):
                mode="mock"
        if self.service and generation and not self.simulation:
            if mode == "test":
                send = True
            elif mode == "camera":
                send = setting(self.db, "live") == "1"
            elif mode == "file":
                if self.demo_armed and code in ("alert","low") and self.demo_incident!=key:
                    self.demo_armed = False
                    # Один и тот же ролик можно открыть как пример, затем как файл.
                    # При повторе не дублировать уже инициированную удалённую отправку.
                    previous = self.db.execute("""
                        SELECT 1 FROM notifications n
                        JOIN incidents i ON i.id=n.incident_id JOIN runs r ON r.id=i.run_id
                        JOIN incidents target ON target.id=? AND
                            (target.local_id=i.local_id OR target.first_ms=i.first_ms)
                        JOIN runs t ON t.id=target.run_id AND t.media_id=r.media_id
                        WHERE n.code IN ('alert','low') AND n.channel='telegram' LIMIT 1
                    """, (key,)).fetchone()
                    self.demo_incident = None if previous else key
                send = key == self.demo_incident
            if code not in ("alert","low") and mode != "test":
                send = send and bool(self.db.execute(
                    "SELECT 1 FROM notifications WHERE incident_id=? AND code='alert' "
                    "AND channel='telegram' AND generation=?", (key, generation)).fetchone())
        ts = time.time()
        stopped = send and not self.service.worker.is_alive()
        self.db.execute("""
            INSERT INTO notifications(incident_id,code,channel,generation,created,status,retry_at,expires,error)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(incident_id,code) DO NOTHING""",
            (key, code, "telegram" if send else "mock", generation if send else "",
             _now(), "Ошибка" if stopped else "В очереди" if send else "Имитация", ts, ts + TTL,
             "Служба остановлена. Проверьте подключение." if stopped else ""))

        if send and not stopped and code=="alert":
            from notify import enqueue_media
            enqueue_media(self.db,key)

    def test_alert(self, *, local=False):
        """Отдельный тест создаётся исключительно из кнопки мастера."""
        if not local and (self.simulation or not self.service or not self.service.ready):
            raise ValueError("Дождитесь подключения к боту")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not local and not setting(self.db, "generation"):
                raise ValueError("Получатель не подтверждён")
            run = self.db.execute("INSERT INTO runs(source,started,mode,origin) VALUES (?,?,'test','test')",
                                  ("Имитация Telegram" if local else "Тест Telegram", _now())).lastrowid
            key = self._record(run, SimpleNamespace(event="alert", incident=1, ms=0), local=local)
        if self.service and not local:
            self.service.wake()
        return key

    def record(self, run, item, *, local=False, new_alerts=None):
        if item.event is None:
            return None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            key = self._record(run, item, local=local, new_alerts=new_alerts)
        if self.service:
            self.service.wake()
        return key

    def _record(self, run, item, *, local=False, new_alerts=None):
        import journal_low
        code = item.event
        if code not in EVENTS:
            raise ValueError("Неизвестный тип события")
        local_id, ms, now = int(item.incident), int(item.ms), _now()
        if local_id < 1 or ms < 0:
            raise ValueError("Недопустимый номер инцидента или время")
        row = self.db.execute(
            "SELECT * FROM incidents WHERE run_id=? AND local_id=?", (run, local_id)
        ).fetchone()
        primary=code in ("alert","low")
        status_only=False
        if row is None:
            if not primary and local:
                return None
            if not primary:
                raise ValueError("Нет первичной тревоги для этого обновления")
            key = self.db.execute("""
                INSERT INTO incidents(run_id,local_id,first_ms,last_ms,state,created)
                VALUES (?,?,?,?,?,?)""", (run, local_id, ms, ms, code, now)).lastrowid
            if code=="low":
                journal_low.register(self.db,key,item,now,"low")
        else:
            key = row["id"]
            low=journal_low.details(self.db,key)
            if row["state"] in (code,"recovered") or (code=="low" and low):
                return key
            if code=="alert" and (not low or low["kind"]!="low"):
                return key
            if low and low["kind"]=="low" and code=="inactive":
                return key
            if ms < row["last_ms"]:
                if local:
                    return key
                raise ValueError("Нарушена последовательность времени инцидента")
            if code=="alert":
                journal_low.escalate(self.db,key,ms,now)
            elif code=="low":
                # У уже обнаруженного падения это уточнение, без второй тревоги и без нового медиа.
                journal_low.register(self.db,key,item,now,"alert")
                self.db.execute("UPDATE incidents SET last_ms=? WHERE id=?",(ms,key))
                status_only=True
            else:
                self.db.execute("UPDATE incidents SET state=?,last_ms=? WHERE id=?", (code, ms, key))
                status_only=bool(low and low["kind"]=="low")
        if code=="alert":
            from reasons import capture
            capture(self.db,key,item)
            if new_alerts is not None:new_alerts.append((key,ms))
        self.db.execute(
            "INSERT INTO history(incident_id,code,video_ms,created) VALUES (?,?,?,?)",
            (key, code, ms, now))
        if status_only:
            return key
        mode, origin = self.db.execute("SELECT mode,origin FROM runs WHERE id=?", (run,)).fetchone()
        # У тестов детектора origin=test, mode=file/camera. Кнопка мастера отдельно запрашивает test.
        local = local or origin in ("legacy","synthetic") or (origin == "test" and mode != "test")
        self._enqueue(key, "test" if mode == "test" else code, "mock" if local else mode)
        return key

    def mark(self, key, code):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            apply_mark(self.db, key, code)

    def entries(self, date="", status="", origin=""):
        from journal_low import FIELDS
        where, fields = [], []
        if date:
            try:
                if datetime.strptime(date, "%Y-%m-%d").date().isoformat() != date:
                    raise ValueError
            except ValueError:
                raise ValueError("Введите дату в формате ГГГГ-ММ-ДД") from None
            where.append("substr(i.created,1,10)=?")
            fields.append(date)
        if origin:
            if origin not in ORIGINS:
                raise ValueError("Неизвестный тип источника")
            where.append("r.origin=?")
            fields.append(origin)
        if status == "open":
            where.append("i.mark IS NULL")
        elif status in MARKS:
            where.append("i.mark=?")
            fields.append(status)
        elif status=="low":
            where.append("l.kind='low'")
        elif status in EVENTS:
            where.append("i.state=?")
            fields.append(status)
        elif status:
            raise ValueError("Неизвестный фильтр")
        filt = " WHERE " + " AND ".join(where) if where else ""
        return self.db.execute(f"""
            SELECT i.*,r.source,r.mode,r.origin,r.media_id,COALESCE(i.mark,'open') AS lifecycle,
                {FIELDS},
                COALESCE((SELECT n.status FROM notifications n WHERE n.incident_id=i.id
                          ORDER BY n.id DESC LIMIT 1),'Без уведомлений') AS delivery
            FROM incidents i JOIN runs r ON r.id=i.run_id
            LEFT JOIN low_episodes l ON l.incident_id=i.id
            """ + filt + " ORDER BY i.id DESC", fields).fetchall()

    def notifications(self, key):
        return self.db.execute("SELECT * FROM notifications WHERE incident_id=? ORDER BY id",
                               (key,)).fetchall()

    def history(self, key):
        return self.db.execute(
            "SELECT * FROM history WHERE incident_id=? ORDER BY id", (key,)
        ).fetchall()

    def directory(self, table):
        if table not in DIRECTORIES:
            raise ValueError("Неизвестный справочник")
        return self.db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()

    def stats(self, origin=None):
        """Общий журнал для V3. Рабочая статистика всегда запрашивает origin='camera'."""
        if origin and origin not in ORIGINS:
            raise ValueError("Неизвестный тип источника")
        summary=dict(self.db.execute("""
            SELECT count(*) AS total, count(*) FILTER(WHERE mark IS NULL) AS open,
            count(*) FILTER(WHERE mark='ack') AS ack,
            count(*) FILTER(WHERE mark='false') AS false,
            count(*) FILTER(WHERE mark='resolved') AS resolved,
            count(*) FILTER(WHERE state='recovered') AS recovered,
            count(*) FILTER(WHERE l.kind='low') AS low,
            count(*) FILTER(WHERE l.kind='alert') AS updated
            FROM incidents i JOIN runs r ON i.run_id=r.id
            LEFT JOIN low_episodes l ON l.incident_id=i.id WHERE (?='' OR r.origin=?)
        """, (origin or "",origin or "")).fetchone())
        has_low=summary.pop("updated") or summary["low"]
        if origin is None and not has_low:
            # Прежний вызов без параметров в журнале без записей низкой позы.
            summary.pop("low")
        else:
            summary["falls"]=summary["total"]-summary["low"]
        return summary

    def export_csv(self, path, date="", status="", origin=""):
        if Path(path).suffix.lower() != ".csv" or Path(path).resolve() == self.path.resolve():
            raise ValueError("Укажите отдельный файл CSV")
        rows = self.entries(date, status, origin)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Инцидент", "Источник", "Время регистрации", "Первая тревога, мс",
                             "Последнее событие, мс", "Состояние", "Решение", "Уведомление",
                             "Тип источника","Тип события","Отметка низкой позы, мс",
                             "Длительность низкой позы, мс","Порог, мс","Демонстрационный порог"])
            for r in rows:
                writer.writerow([r["id"], _safe_cell(r["source"]), r["created"], r["first_ms"],
                                 r["last_ms"], EVENTS.get(r["state"], "Неизвестно"),
                                 MARKS.get(r["mark"], "Ожидается"), r["delivery"], ORIGINS[r["origin"]],
                                 EVENTS[r["kind"]],r["low_at_ms"],r["low_ms"],r["low_threshold_ms"],
                                 {0:"Нет",1:"Да"}.get(r["low_demo"],"")])
        return len(rows)
    def markers(self, run):
        from journal_low import FIELDS
        return self.db.execute(f"""SELECT i.id,i.first_ms,i.state,i.mark,{FIELDS}
            FROM incidents i LEFT JOIN low_episodes l ON l.incident_id=i.id
            WHERE i.run_id=? ORDER BY i.first_ms,i.id""", (run,)).fetchall()

    def update_metrics(self, run, duration_ms, frames, known, fps):
        """Перемотка назад не вычитает обработанные наблюдения и не прибавляет их повторно."""
        if not (duration_ms >= 0 and 0 <= known <= frames):
            raise ValueError("Нарушена согласованность метрик сеанса")
        rate = float(fps) if fps and math.isfinite(fps) and fps > 0 else None
        with self.db:
            self.db.execute("""
                INSERT INTO run_metrics(run_id,duration_ms,frames,known,fps,updated)
                VALUES (?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
                    duration_ms=excluded.duration_ms, frames=excluded.frames,
                    known=excluded.known, fps=excluded.fps, updated=excluded.updated
                WHERE excluded.frames>run_metrics.frames OR (
                    excluded.frames=run_metrics.frames AND excluded.duration_ms>=run_metrics.duration_ms)
                """, (run, int(duration_ms), int(frames), int(known), rate, _now()))

    def metrics(self, origin="camera"):
        """Скорость взвешена по времени вычислений, без сеансов с неизвестной скоростью."""
        if origin and origin not in ORIGINS:
            raise ValueError("Неизвестный тип источника")
        values = self.db.execute("""
            SELECT count(*) runs, coalesce(sum(m.frames),0) frames, coalesce(sum(m.known),0) known,
                coalesce(sum(m.duration_ms),0) duration_ms,
                (sum(m.frames) FILTER(WHERE m.fps IS NOT NULL))/sum(m.frames/m.fps) fps
            FROM run_metrics m JOIN runs r ON r.id=m.run_id
            WHERE (?='' OR r.origin=?)""", (origin, origin)).fetchone()
        return dict(values)

    def annotate(self, run, ms, label, incident_id=None, note=""):
        """Добавить редакцию разметки в точке времени, не изменяя прогноз и историю сигналов."""
        if label not in ANNOTATIONS:
            raise ValueError("Неизвестная метка")
        if type(ms) is not int or ms < 0:
            raise ValueError("Нужна метка времени в миллисекундах")
        note = str(note).strip()
        if len(note) > 500:
            raise ValueError("Допустимо не более 500 знаков")
        with self.db as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT id FROM runs WHERE id=?", (run,)).fetchone():
                raise ValueError("Сеанс не найден")
            if incident_id is not None and not c.execute(
                    "SELECT 1 FROM incidents WHERE id=? AND run_id=?", (incident_id,run)).fetchone():
                raise ValueError("Происшествие из другого сеанса")
            last = c.execute("""SELECT * FROM annotations WHERE run_id=? AND ms=?
                                ORDER BY revision DESC LIMIT 1""", (run,ms)).fetchone()
            if last and (last["label"], last["incident_id"], last["note"]) == (label,incident_id,note):
                return last["id"]
            revision = last["revision"] + 1 if last else 1
            return c.execute("""INSERT INTO annotations(run_id,incident_id,ms,label,note,revision,review,created)
                VALUES (?,?,?,?,?,?,'pending',?)""",
                (run, incident_id, ms, label, note, revision, _now())).lastrowid

    def review_annotation(self, annotation_id, accepted):
        """Явная пользовательская проверка. Любое исправление метки требует новой проверки."""
        if type(accepted) is not bool:
            raise ValueError("Укажите решение по разметке")
        with self.db as c:
            c.execute("BEGIN IMMEDIATE")
            r = c.execute("""SELECT * FROM annotations a WHERE id=? AND NOT EXISTS (
                     SELECT 1 FROM annotations b WHERE a.run_id=b.run_id AND a.ms=b.ms
                     AND b.revision>a.revision)""", (annotation_id,)).fetchone()
            if not r:
                raise ValueError("Запись отсутствует или есть более новая редакция")
            review = "accepted" if accepted else "rejected"
            if r["review"] == review:
                return r["id"]
            return c.execute("""INSERT INTO annotations(run_id,incident_id,ms,label,note,revision,review,created)
                VALUES (?,?,?,?,?,?,?,?)""", (r["run_id"], r["incident_id"], r["ms"], r["label"],
                           r["note"], r["revision"]+1, review, _now())).lastrowid

    def annotations(self, run=None, *, history=False):
        filt = "" if history else """AND NOT EXISTS (
            SELECT 1 FROM annotations b WHERE b.run_id=a.run_id AND b.ms=a.ms AND b.revision>a.revision)"""
        return self.db.execute("""SELECT a.*,r.media_id,r.origin FROM annotations a
            JOIN runs r ON r.id=a.run_id WHERE (? IS NULL OR a.run_id=?) """ +
            filt + " ORDER BY a.run_id,a.ms,a.revision", (run,run)).fetchall()

    def export_annotations(self, path, run=None):
        """Обезличенные ключи источников и все редакции. Для обучения нужны проверенные версии."""
        ext = Path(path).suffix.lower()
        if ext not in {".csv", ".json"} or Path(path).resolve() == self.path.resolve():
            raise ValueError("Нужен отдельный CSV или JSON")
        records = [dict(r) for r in self.annotations(run,history=True)]
        version = "fallguard.annotations/1"
        if ext == ".json":
            with open(path, "w", encoding="utf-8") as out:
                json.dump({"schema":version, "exported_at":_now(), "annotations":records},
                          out, ensure_ascii=False, indent=2)
        else:
            with open(path,"w",encoding="utf-8-sig",newline="") as out:
                writer = csv.writer(out,delimiter=";")
                writer.writerow(["Формат", "Запись", "Сеанс", "Отпечаток SHA-256", "Тип источника",
                                 "Время, мс", "Инцидент", "Код", "Метка", "Редакция", "Проверка",
                                 "Создано", "Комментарий"])
                for r in records:
                    writer.writerow([version,r["id"],r["run_id"],r["media_id"],ORIGINS[r["origin"]],
                                     r["ms"],r["incident_id"],r["label"],ANNOTATIONS[r["label"]],
                                     r["revision"],REVIEWS[r["review"]],r["created"],_safe_cell(r["note"])])
        return len(records)
