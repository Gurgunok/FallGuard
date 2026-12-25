"""Учёт длительной низкой позы. Номер происшествия сохраняется при уточнении риска."""

from journal import save, setting

LOW_MESSAGE = "Длительная низкая поза. Проверьте состояние человека"
FIELDS = """COALESCE(l.kind,'alert') AS kind, l.low_ms,l.low_threshold_ms,l.low_demo,l.low_at_ms"""


def _extend_queue(c):
    """Расширить только CHECK кодов. Ссылки клавиатур и ключи очереди сохраняются."""
    sql = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='notifications'").fetchone()[0]
    if "'low'" in sql:
        return
    clause = "CHECK(code IN ('alert','inactive','recovered','test'))"
    original = "CREATE TABLE notifications "
    if not sql.startswith(original) or sql.count(clause) != 1:
        raise ValueError("Неизвестный формат очереди уведомлений. Перенос отменён.")
    # В SQLite список CHECK меняется только заменой таблицы. Внешние ключи не отключаем.
    # Дополнительные объекты частной сборки нельзя потерять при обновлении.
    extras = c.execute("""SELECT 1 FROM sqlite_master WHERE tbl_name='notifications'
        AND type IN ('trigger','index') AND sql IS NOT NULL AND name!='ix_notify_due'""").fetchone()
    if extras:
        raise ValueError("Очередь имеет нестандартные индексы либо триггеры. Перенос отменён.")
    c.execute(sql.replace(original,"CREATE TABLE notifications_extended ",1)
              .replace(clause,"CHECK(code IN ('alert','inactive','recovered','test','low'))",1))
    c.execute("INSERT INTO notifications_extended SELECT * FROM notifications")
    if c.execute("SELECT * FROM notifications EXCEPT SELECT * FROM notifications_extended").fetchone():
        raise ValueError("Не совпадают данные очереди уведомлений")
    c.execute("CREATE TEMP TABLE saved_keyboards AS SELECT * FROM telegram_keyboards")
    c.execute("DELETE FROM telegram_keyboards")
    c.execute("DROP TABLE notifications")
    c.execute("ALTER TABLE notifications_extended RENAME TO notifications")
    c.execute("CREATE INDEX ix_notify_due ON notifications(generation,status,retry_at)")
    c.execute("INSERT INTO telegram_keyboards SELECT * FROM saved_keyboards")
    c.execute("DROP TABLE temp.saved_keyboards")


def migrate(c):
    """Включено в общую транзакцию расширения журнала. Не меняет настройки связи."""
    if not c.in_transaction:
        raise RuntimeError("Обновление очереди требует транзакции")
    _extend_queue(c)
    c.execute("""CREATE TABLE IF NOT EXISTS low_episodes(
        incident_id INTEGER PRIMARY KEY REFERENCES incidents(id),
        kind TEXT NOT NULL CHECK(kind IN ('alert','low')),
        low_at_ms INTEGER NOT NULL CHECK(low_at_ms>=0),
        low_ms INTEGER NOT NULL CHECK(low_ms>=low_threshold_ms),
        low_threshold_ms INTEGER NOT NULL,
        low_demo INTEGER NOT NULL CHECK(low_demo IN (0,1)),
        low_created TEXT NOT NULL,
        CHECK((low_demo=1 AND low_threshold_ms=5000) OR
              (low_demo=0 AND low_threshold_ms BETWEEN 10000 AND 300000)))""")
    save(c,posture_revision=1)


def options(journal):
    c = journal.db
    raw = setting(c,"low_seconds","30")
    seconds = int(raw) if raw.isdecimal() and len(raw)<=3 and 10<=int(raw)<=300 else 30
    return dict(seconds=seconds,demo=journal.low_demo,
                outbound=(not journal.simulation and bool(setting(c,"generation"))
                          and setting(c,"low_outbound")=="1"))


def configure(journal,seconds,demo,outbound):
    if type(seconds) is not int or not 10<=seconds<=300:
        raise ValueError("Задайте рабочий порог от 10 до 300 секунд")
    if type(demo) is not bool or type(outbound) is not bool:
        raise ValueError("Проверьте переключатели предупреждения")
    with journal.db as c:
        c.execute("BEGIN IMMEDIATE")
        if outbound and (journal.simulation or not setting(c,"generation")):
            raise ValueError("Для отправки предупреждений нужна подтверждённая привязка")
        save(c,low_seconds=seconds)
        if not journal.simulation:
            save(c,low_outbound=int(outbound))
            if not outbound:
                c.execute("""UPDATE notifications SET status='Отменено',
                        error='Выключены предупреждения о низкой позе'
                        WHERE code='low' AND status='В очереди'""")
    journal.low_demo=demo
    return options(journal)


def details(c,key):
    return c.execute("SELECT * FROM low_episodes WHERE incident_id=?",(key,)).fetchone()


def register(c,key,item,stamp,kind):
    duration=int(item.low_ms)
    threshold=int(item.low_threshold_ms)
    demo=bool(item.low_demo)
    if duration<threshold or (threshold!=5000 if demo else not 10000<=threshold<=300000):
        raise ValueError("Неподтверждённое предупреждение о низкой позе")
    c.execute("""INSERT INTO low_episodes
         (incident_id,kind,low_at_ms,low_ms,low_threshold_ms,low_demo,low_created)
         VALUES(?,?,?,?,?,?,?)""",(key,kind,int(item.ms),duration,threshold,int(demo),stamp))


def escalate(c,key,ms,stamp):
    # Предыдущее решение остаётся в истории. Обычная тревога требует отдельной проверки.
    c.execute("UPDATE low_episodes SET kind='alert' WHERE incident_id=?",(key,))
    c.execute("""UPDATE incidents SET state='alert',first_ms=?,last_ms=?,created=?,mark=NULL
                 WHERE id=?""",(ms,ms,stamp,key))
    c.execute("""UPDATE notifications SET status='Отменено',error='Зафиксирована тревога о падении'
                 WHERE incident_id=? AND code='low' AND status='В очереди'""",(key,))


def duration_text(ms):
    return f"{ms/1000:.3f}".rstrip("0").rstrip(".").replace(".",",")+" с"


def why(c,key):
    from reasons import why as explain
    low=details(c,key)
    if not low:
        return explain(c,key)
    mode="Демонстрационный" if low["low_demo"] else "Экспериментальный"
    note=(f"Длительность подтверждённой низкой позы   {duration_text(low['low_ms'])}.\n"
          f"{mode} порог   {duration_text(low['low_threshold_ms'])}.\n"
          f"Отметка по времени источника   {duration_text(low['low_at_ms'])}.\n"
          "Неопределённые интервалы не засчитываются. Камера не подтверждает контакт с полом "
          "или состояние здоровья.")
    if low["kind"]=="alert":
        return explain(c,key)+"\n\n"+note
    run=c.execute("""SELECT r.id,r.source FROM runs r JOIN incidents i ON i.run_id=r.id
                   WHERE i.id=?""",(key,)).fetchone()
    return (f"Предупреждение № {key}   ·   Сеанс № {run['id']}\n{run['source']}\n"
            f"{low['low_created'].replace('T',' ')}\n\n{LOW_MESSAGE}.\n{note}")
