"""Изолированное хранение. Все изображения синтетические, транспорт не подключается."""
from contextlib import closing
import errno
import io
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import av
import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
import incident_media as media
import incident_media_codec as codec
import incident_media_store as store
import journal


def observation(ms,index=None,*,color=(40,100,210),valid=True,dx=0):
    p={i:(x+dx,y,.97) for i,x,y in [(11,62,32),(12,98,32),(23,62,74),(24,98,74),
                                      (25,62,90),(26,98,90),(27,62,108),(28,98,108),
                                      (13,43,48),(14,117,48),(15,31,64),(16,129,64)]}
    return SimpleNamespace(ms=ms,incident=index,event="alert" if index else None,
          phase="fall" if index else "normal",pose=True if valid else None,points=p,
          original=np.full((120,160,3),color,np.uint8),quality=.97, trusted=valid)


class Fixture(unittest.TestCase):
    def setUp(self):
        area=ROOT/"evidence/v42/media"
        area.mkdir(exist_ok=True,parents=True)
        tmp=tempfile.TemporaryDirectory(dir=area)
        self.addCleanup(tmp.cleanup)
        self.area=Path(tmp.name)
        self.path=self.area/"Тест.sqlite"
        self.db=journal.Journal(self.path)
        self.addCleanup(lambda: self.db.close())
        self.run=self.db.start("Техническая проверка",camera_index=41)

    @property
    def rec(self):
        return self.db.media

    def frame(self,ms,idx=None,**kwargs):
        item=observation(ms,idx,**kwargs)
        alerts=[]
        key=self.db.record(self.run,item,new_alerts=alerts) if idx is not None else None
        self.rec.feed(self.run,item,alerts)
        return key

    def link(self):
        # Фиктивная привязка. __enter__, настоящий транспорт и сеть не используются.
        with self.db.db as c:
            journal.save(c,live=1,generation="isolated",chat=51,user=51,bot=71)
        self.db.service=SimpleNamespace(worker=SimpleNamespace(is_alive=lambda:True),
            wake=lambda:None,stop=lambda:None)

    def partial(self):
        self.frame(0)
        key=self.frame(100,1)
        self.frame(325)
        self.rec.stop(self.run)
        self.assertTrue(self.rec.wait())
        return key


class IncidentMediaTests(Fixture):
    def test_transactional_upgrade(self):
        """Добавление схемы откатывается вместе с вызывающей транзакцией."""
        with closing(sqlite3.connect(":memory:")) as c:
            for table,ddl in (("settings","key TEXT PRIMARY KEY,value TEXT"),
                              ("incidents","id INTEGER PRIMARY KEY,run_id INTEGER,first_ms INTEGER"),
                              ("runs","id INTEGER PRIMARY KEY")):
                c.execute(f"CREATE TABLE {table}({ddl})")
            c.execute("BEGIN")
            media.migrate(c)
            media.migrate(c)
            self.assertTrue(c.in_transaction)
            c.rollback()
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='incident_media'").fetchone())
            self.assertIsNone(c.execute("SELECT 1 FROM settings").fetchone())

    def test_default_and_consent(self):
        """По умолчанию буфера и файлов нет. Согласия на два канала независимы."""
        self.assertEqual(media.policy(self.db),dict(local="off",private=True,retention=7,
                                              photo=False,video="off",remote="skeleton"))
        self.frame(0)
        key=self.frame(100,1)
        self.assertFalse(self.rec._ring)
        self.assertEqual(media.info(self.db,key)["status"],"off")
        self.assertFalse((self.area/"incident_media").exists())
        for kwargs in (dict(local="original",consent_local=True),dict(video="auto"),
                       dict(private=False,local="original"),
                       dict(private=False,remote="original",consent_local=True),dict(retention=-1)):
            with self.assertRaises(ValueError):
                media.configure(self.db,**kwargs)
        media.configure(self.db,private=False,local="original",consent_local=True)
        self.assertEqual(media.policy(self.db)["remote"],"skeleton")

    def test_private_render(self):
        """Фон, миниатюры и слабые точки не зависят от исходных пикселей."""
        a=observation(44,color=(255,0,255))
        b=observation(44,color=(0,255,0))
        a.points[16]=(90,58,.12)
        b.points.pop(16)
        a.frame=a.original
        a.skeleton=a.original
        a.points[0]=(10,10,.99)
        a.points[28]=(float("nan"),11,.99)
        b.points.pop(28)
        samples=[codec.sample(x) for x in (a,b)]
        self.assertTrue(all(x.pixels is None for x in samples))
        safe=samples[0].draw("skeleton")
        self.assertEqual(codec.jpeg(safe),codec.jpeg(samples[1].draw("skeleton")))
        self.assertEqual(safe.shape,(480,640,3))
        self.assertEqual(tuple(safe[0,0]),codec.BACKGROUND)
        self.assertGreater(int(np.count_nonzero(safe[:,:,0]>150)),0)
        a.trusted=False
        self.assertTrue((codec.sample(a).draw("skeleton")==codec.BACKGROUND).all())
        a.trusted=True
        a.points[23]=(80,90,.16)
        self.assertFalse(codec.sample(a).points)

    def test_vfr_5_plus_10(self):
        """Фрагмент от t0−5 до t0+10 использует реальные нерегулярные интервалы."""
        media.configure(self.db,local="skeleton")
        clock=sorted(set(range(0,16001,250)) | {4857,5187,5839,6011,7099,11420})
        for t in clock:
            key=self.frame(t,1 if t==6000 else None,dx=t%9)
            if t==6000:
                alert=key
                self.assertEqual(media.info(self.db,key)["status"],"collecting")
        self.assertTrue(self.rec.wait(8))
        d=media.info(self.db,alert)
        self.assertEqual((d["status"],d["duration_ms"],d["trigger_ms"]),("ready",15000,5000))
        saved=media.playback_path(self.db,alert)
        self.assertFalse(Path(store.get(self.db.db,alert)["relative_path"]).is_absolute())
        expected=[t-1000 for t in clock if t>=1000 and t!=6011]
        codec.validate(saved,expected,threading.Event())
        thumb=media.thumbnail(self.db,alert)
        self.assertTrue(thumb.startswith(b"\xff\xd8"))
        self.assertFalse(list(self.area.rglob("*.part.mp4")))

    def test_short_disconnect_source_and_seek(self):
        """Остановленный источник и следующая камера сохраняют разные короткие фрагменты."""
        media.configure(self.db,private=False,local="original",consent_local=True)
        self.frame(0,color=(220,0,0))
        a=self.frame(100,1,color=(220,0,0))
        self.frame(180,color=(220,0,0))
        self.rec.stop(self.run,"Отключение устройства")
        self.run=self.db.start("Новая камера",camera_index=77)
        b=self.frame(0,1,color=(0,0,220))
        self.frame(200,color=(0,0,220))
        self.rec.feed(self.run,observation(0),discontinuity=True)
        self.assertTrue(self.rec.wait())
        for key,duration,channel in ((a,180,0),(b,200,2)):
            info=media.info(self.db,key)
            self.assertEqual((info["status"],info["duration_ms"]),("partial",duration))
            with av.open(str(media.playback_path(self.db,key))) as src:
                images=[f.to_ndarray(format="bgr24") for f in src.decode(video=0)]
            self.assertTrue(all(im[:,:,channel].mean()>180 for im in images))
        self.assertFalse(self.rec._ring)

    def test_no_substitute(self):
        """Ненадёжное наблюдение при тревоге не заменяется более поздним снимком."""
        self.link()
        media.configure(self.db,photo=True)
        key=self.frame(500,1,valid=False)
        self.frame(510)
        self.assertTrue(self.rec.wait())
        r=store.get(self.db.db,key)
        self.assertEqual(r["photo_status"],"error")
        self.assertEqual(self.db.db.execute("SELECT status FROM telegram_media "
                           "WHERE incident_id=? AND kind='photo'",(key,)).fetchone()[0],"Недоступно")
        self.assertFalse(self.rec._ring)
        self.assertFalse((self.area/"incident_media").exists())

    def test_overlapping_alerts_and_limits(self):
        """Три пересекающихся события помещаются в лимит, четвёртое не блокирует сигнал."""
        media.configure(self.db,local="skeleton")
        for t in range(0,6090,10):
            self.frame(t)
        self.assertLessEqual(len(self.rec._ring),media.MAX_RING)
        self.assertLessEqual(self.rec._ring[-1].ms-self.rec._ring[0].ms,5000)
        keys=[self.frame(6100+100*n,n) for n in range(1,5)]
        self.assertEqual(len(self.rec._active),media.MAX_CLIPS)
        self.assertEqual(media.info(self.db,keys[-1])["reason"],media.BUSY)
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0],4)
        self.frame(7000)
        self.rec.stop(self.run)
        self.assertTrue(self.rec.wait(10))
        self.assertEqual(len({media.playback_path(self.db,k) for k in keys[:-1]}),3)

    def test_disk_full_and_codec(self):
        """Недостаток места и сбой кодека не удаляют событие или текстовую тревогу."""
        self.link()
        media.configure(self.db,local="skeleton",video="auto")
        for i,error in enumerate([OSError(errno.ENOSPC,"контрольная строка"),RuntimeError("закрытая строка")],1):
            def failing(path,*args):
                path.write_bytes(b"partial")
                raise error
            self.rec._encoder=failing
            key=self.frame(0,i)
            self.frame(100)
            self.rec.stop(self.run)
            self.assertTrue(self.rec.wait())
            r=media.info(self.db,key)
            self.assertEqual(r["status"],"error")
            self.assertNotIn("строка",r["reason"])
            if i==1:
                self.assertIn("места",r["reason"])
            self.assertFalse(list(self.area.rglob("*.mp4")))
            self.assertEqual(self.db.db.execute("SELECT status FROM notifications WHERE incident_id=?",
                                                (key,)).fetchone()[0],"В очереди")

    def test_privacy_during_encode(self):
        """Смена режима обнуляет оригиналы даже внутри заторможенного кодека."""
        media.configure(self.db,private=False,local="original",consent_local=True)
        blocked,release=threading.Event(),threading.Event()
        observed=[]
        def delayed(path,samples,content,stop):
            observed.extend(s.pixels for s in samples)
            blocked.set()
            release.wait(5)
            path.write_bytes(b"cancel")
        self.rec._encoder=delayed
        key=self.frame(0,1)
        self.frame(200)
        self.rec.stop(self.run)
        try:
            self.assertTrue(blocked.wait(3))
            self.assertGreater(observed[0].max(),0)
            media.configure(self.db,private=True)
            self.assertTrue(all(img.max()==0 for img in observed))
        finally:
            release.set()
        self.assertTrue(self.rec.wait())
        self.assertEqual(media.info(self.db,key)["status"],"cancelled")
        self.assertEqual(media.policy(self.db)["local"],"skeleton")
        self.assertFalse(list(self.area.rglob("*.mp4")))

    def test_expiry_and_delete(self):
        """Для автоудаления и ручного подтверждения используются только известные файлы."""
        media.configure(self.db,local="skeleton",retention=1)
        key=self.partial()
        path=media.playback_path(self.db,key)
        another=path.parent/"другой.mp4"
        another.write_bytes(b"owner")
        expires=store.get(self.db.db,key)["expires_at"]
        self.assertEqual(media.cleanup(self.db,expires-1),0)
        self.assertEqual(media.cleanup(self.db,expires),1)
        self.assertFalse(path.exists())
        self.assertEqual(media.info(self.db,key)["status"],"expired")
        self.assertEqual(another.read_bytes(),b"owner")
        key=self.frame(0,2)
        self.frame(200)
        self.rec.stop()
        self.assertTrue(self.rec.wait())
        with self.assertRaises(ValueError):
            media.delete(self.db,key)
        self.assertEqual(media.delete(self.db,key,confirmed=True)["status"],"deleted")
        self.assertEqual(self.db.db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0],2)
        self.assertEqual(another.read_bytes(),b"owner")

    def test_missing_and_untrusted_path(self):
        """Подмена ссылки и содержимого не разрешает чтение или удаление стороннего файла."""
        media.configure(self.db,local="skeleton")
        key=self.partial()
        real=media.playback_path(self.db,key)
        owner=self.area/"исходник.mp4"
        owner.write_bytes(b"owner")
        with self.db.db as c:
            c.execute("UPDATE incident_media SET relative_path=? WHERE incident_id=?",(str(owner),key))
        self.assertFalse(media.info(self.db,key)["available"])
        with self.assertRaises(ValueError):
            media.delete(self.db,key,confirmed=True)
        self.assertEqual(owner.read_bytes(),b"owner")
        with self.db.db as c:
            c.execute("UPDATE incident_media SET relative_path=? WHERE incident_id=?",(real.name,key))
        real.write_bytes(b"foreign")
        with self.assertRaises(ValueError):
            media.delete(self.db,key,confirmed=True)
        self.assertEqual(real.read_bytes(),b"foreign")
        real.unlink()
        self.assertEqual(media.info(self.db,key)["status"],"missing")

    def test_skeleton_delivery_original_local(self):
        """Разрешённое локально изображение не попадает в приватную отправку."""
        self.link()
        media.configure(self.db,private=False,local="original",consent_local=True,video="auto")
        key=self.partial()
        data=media.video_bytes(self.db,key,self.run,"isolated")
        with av.open(io.BytesIO(data)) as container:
            image=next(container.decode(video=0)).to_ndarray(format="bgr24")
        self.assertLess(abs(int(image[0,0,2])-codec.BACKGROUND[2]),10)
        self.assertEqual(len(list(self.area.rglob("*.mp4"))),2)
        for args in ((key,self.run+1,"isolated"),(key,self.run,"other")):
            with self.assertRaises(ValueError):
                media.video_bytes(self.db,*args)
        with patch.object(store,"VIDEO_LIMIT",20),self.assertRaisesRegex(ValueError,"слишком"):
            media.video_bytes(self.db,key,self.run,"isolated")
        media.configure(self.db,private=True)
        self.assertFalse(media.available(self.db,key,self.run,"isolated","video"))
        self.assertIsNone(media.thumbnail(self.db,key))
        media.delete(self.db,key,confirmed=True)
        self.assertFalse(list(self.area.rglob("*.mp4")))

    def test_restart_default_privacy(self):
        """После перезапуска исходная запись скрыта, привязка сохранена."""
        self.link()
        media.configure(self.db,private=False,local="original",consent_local=True,remote="original",
                        consent_remote=True,photo=True)
        key=self.partial()
        self.db.close()
        self.db=journal.Journal(self.path)
        p=media.policy(self.db)
        self.assertTrue(p["private"])
        self.assertEqual((p["local"],p["remote"]),("skeleton","skeleton"))
        self.assertFalse(media.info(self.db,key)["available"])
        self.assertEqual(journal.setting(self.db.db,"generation"),"isolated")

    def test_duplicate_and_wrong_session(self):
        """Чужая пара ID и повтор не создают новую запись. Данные не переносятся при перемотке."""
        media.configure(self.db,local="skeleton")
        key=self.partial()
        source=media.playback_path(self.db,key)
        digest=store.digest(source)
        self.rec.feed(self.run,observation(100),[(key,100)])
        self.assertFalse(self.rec._active)
        other=self.db.start("Второй",camera_index=12)
        self.rec.feed(other,observation(100),[(key,100)])
        self.assertFalse(self.rec._active)
        self.rec.feed(other,observation(0),discontinuity=True)
        self.assertFalse(self.rec._ring)
        self.assertEqual(store.digest(source),digest)

    def test_photo_only_and_unpair(self):
        """Один снимок в памяти, без клипа, после отвязки доступ закрыт."""
        self.link()
        media.configure(self.db,photo=True)
        key=self.frame(250,1)
        self.assertTrue(self.rec.wait())
        self.assertTrue(media.available(self.db,key,self.run,"isolated","photo"))
        self.assertEqual(media.info(self.db,key)["status"],"off")
        self.assertFalse(self.rec._ring)
        self.assertFalse(list(self.area.rglob("*.mp4")))
        self.assertFalse(list(self.area.rglob("*.jpg")))
        with self.db.db as c:
            media.revoke(c,"isolated")
        self.assertFalse(media.available(self.db,key,self.run,"isolated","photo"))
        self.assertFalse(media.policy(self.db)["photo"])

    def test_close_partial(self):
        """Закрытие завершает пригодный неполный фрагмент."""
        media.configure(self.db,local="skeleton")
        key=self.frame(0,1)
        self.frame(320)
        self.rec.close()
        self.assertEqual(media.info(self.db,key)["status"],"partial")

    def test_exact_snapshot_missing(self):
        """Новое изображение спустя 80 мс не заменяет отсутствующий t0."""
        self.link()
        media.configure(self.db,photo=True,local="skeleton",video="auto")
        key=self.db.record(self.run,observation(100,1))
        self.rec.feed(self.run,observation(180),[(key,100)])
        self.frame(400)
        self.rec.stop()
        self.assertTrue(self.rec.wait())
        r=store.get(self.db.db,key)
        self.assertEqual((r["photo_status"],r["status"]),("error","error"))
        self.assertFalse(media.available(self.db,key,self.run,"isolated","photo"))
        self.assertFalse(list(self.area.rglob("*.mp4")))

    def test_independent_snapshot_worker(self):
        """Пока первый кодек заблокирован, другое событие и снимок обрабатываются."""
        self.link()
        media.configure(self.db,local="skeleton",photo=True,video="auto")
        busy,release=threading.Event(),threading.Event()
        snapshot=threading.Event()
        def delayed(*args):
            busy.set()
            release.wait(5)
            codec.encode(*args)
        observed=[]
        def ready(path,key,run,generation,kind,payload):
            observed.append((key,kind))
            if kind=="photo" and key==2:
                snapshot.set()
        self.rec._encoder=delayed
        self.rec._ready=ready
        try:
            first=self.frame(0,1)
            self.frame(500)
            self.rec.stop()
            self.assertTrue(busy.wait(2))
            second=self.frame(550,2)
            self.assertTrue(snapshot.wait(2))
            self.assertNotIn((first,"video"),observed)
            self.assertIn((second,"photo"),observed)
            self.assertEqual(media.info(self.db,first)["status"],"encoding")
            self.frame(700)
            self.rec.stop()
        finally:
            release.set()
        self.assertTrue(self.rec.wait(5))
        self.assertIn((first,"video"),observed)
        self.assertIn((second,"video"),observed)

    def test_late_revocation_photo(self):
        """Отзыв во время подготовки JPEG прекращает даже уже начатое задание."""
        self.link()
        media.configure(self.db,private=False,photo=True,remote="original",consent_remote=True)
        busy,release=threading.Event(),threading.Event()
        def delayed(img):
            busy.set()
            release.wait(3)
            return b"\xff\xd8synthetic"
        with patch.object(codec,"jpeg",side_effect=delayed),patch.object(self.rec,"_ready") as ready:
            try:
                key=self.frame(0,1)
                self.assertTrue(busy.wait(2))
                with self.db.db as c:
                    media.revoke(c,"isolated")
            finally:
                release.set()
            self.assertTrue(self.rec.wait())
            ready.assert_not_called()
        self.assertEqual(store.get(self.db.db,key)["photo_status"],"cancelled")
        self.assertFalse(media.available(self.db,key,self.run,"isolated","photo"))

    def test_alert_during_local_only(self):
        """Новое разрешение после t0 не даёт прав на отправку старого ролика."""
        self.link()
        media.configure(self.db,local="skeleton")
        key=self.frame(0,1)
        media.configure(self.db,video="auto",photo=True)
        self.frame(200)
        self.rec.stop()
        self.assertTrue(self.rec.wait())
        self.assertTrue(media.info(self.db,key)["available"])
        for kind in ("photo","video"):
            self.assertFalse(media.available(self.db,key,self.run,"isolated",kind))

    def test_memory_database(self):
        """Во временной БД нет неявной записи в рабочий каталог."""
        with journal.Journal(":memory:",simulation=True) as db:
            media.configure(db,local="skeleton")
            run=db.start("Проверка",camera_index=100)
            key=db.record(run,observation(0,1))
            db.media.feed(run,observation(0),[(key,0)])
            self.assertEqual(media.info(db,key)["status"],"error")
            self.assertIsNone(db.media.path)

    def test_saturated_photo_queue(self):
        """Очередь снимков ограничена. Пятый материал отмечается недоступным сразу."""
        self.link()
        media.configure(self.db,photo=True)
        busy,release=threading.Event(),threading.Event()
        def delayed(image):
            busy.set()
            release.wait(3)
            return b"\xff\xd8test"
        with patch.object(codec,"jpeg",side_effect=delayed):
            try:
                self.frame(0,1)
                self.assertTrue(busy.wait(2))
                for n in range(2,media.MAX_PHOTOS+2):
                    key=self.frame(n*100,n)
                row=store.get(self.db.db,key)
                self.assertEqual((row["photo_status"],row["photo_reason"]),("error",media.BUSY))
                self.assertEqual(self.db.db.execute("SELECT status FROM telegram_media "
                        "WHERE incident_id=? AND kind='photo'",(key,)).fetchone()[0],"Недоступно")
            finally:
                media.configure(self.db,photo=False)
                release.set()
            self.assertTrue(self.rec.wait())

    def test_unclean_restart_and_sandbox(self):
        """Имитация не очищает чужой журнал, штатный запуск закрывает незавершённое задание."""
        media.configure(self.db,private=False,local="original",consent_local=True)
        key=self.db.record(self.run,observation(0,1))
        with self.db.db as c:
            c.execute("""INSERT INTO incident_media(incident_id,run_id,t0_ms,created_at,
                      storage_key,status,content) VALUES(?,?,0,?,?,?,?)""",
                      (key,self.run,time.time(),"a"*32,"encoding","original"))
        r=store.get(self.db.db,key)
        temp=store.managed_path(self.db.db,r,create=True,temp=True)
        temp.write_bytes(b"unfinished")
        with journal.Journal(self.path,simulation=True) as alternate:
            self.assertFalse(media.policy(alternate)["private"])
            self.assertEqual(media.info(alternate,key)["status"],"encoding")
            self.assertTrue(temp.exists())
        self.db.close()
        self.db=journal.Journal(self.path)
        self.assertFalse(temp.exists())
        self.assertTrue(media.policy(self.db)["private"])
        self.assertEqual(media.info(self.db,key)["status"],"error")

    def test_timed_shutdown(self):
        """Остановка с ограничением времени не оставляет готового файла от зависшего кодека."""
        media.configure(self.db,local="skeleton")
        busy,release=threading.Event(),threading.Event()
        def delayed(path,samples,content,stop):
            busy.set()
            release.wait(3)
            path.write_bytes(b"unfinished")
        self.rec._encoder=delayed
        key=self.frame(0,1)
        self.frame(200)
        self.rec.stop()
        try:
            self.assertTrue(busy.wait(2))
            self.rec.close(timeout=.015)
            self.assertEqual(media.info(self.db,key)["status"],"error")
        finally:
            release.set()
        self.assertTrue(self.rec.wait())
        self.assertFalse(list(self.area.rglob("*.mp4")))

    def test_identity_change(self):
        """Резкая смена объекта и повторный захват отделяют истории двух людей."""
        media.configure(self.db,private=False,local="original",consent_local=True)
        first=self.frame(0,1,color=(220,0,0))
        self.frame(100,color=(220,0,0))
        short=observation(200,color=(220,0,0),valid=False)
        short.tracking_lost=True
        short.posture="Недостаточно данных"
        self.rec.feed(self.run,short)
        self.assertIn(first,self.rec._active)
        jump=observation(300,color=(0,0,220),valid=False)
        jump.tracking_lost=True
        jump.posture="Отслеживание потеряно"
        self.rec.feed(self.run,jump)
        self.assertFalse(self.rec._ring)
        self.assertNotIn(first,self.rec._active)
        reacquired=observation(400,color=(0,0,220))
        reacquired.tracking="повторный захват"
        self.rec.feed(self.run,reacquired)
        self.assertFalse(self.rec._ring)
        second=self.frame(500,2,color=(0,0,220))
        self.frame(600,color=(0,0,220))
        reacquired.ms=700
        self.rec.feed(self.run,reacquired)
        self.assertFalse(self.rec._ring)
        self.assertTrue(self.rec.wait())
        for key,a,b,channel in ((first,0,200,0),(second,500,600,2)):
            r=store.get(self.db.db,key)
            self.assertEqual((r["first_ms"],r["last_ms"],r["status"]),(a,b,"partial"))
            self.assertIn("непрерывность",r["reason"])
            with av.open(str(media.playback_path(self.db,key))) as src:
                self.assertTrue(all(f.to_ndarray(format="bgr24")[:,:,channel].mean()>180
                                    for f in src.decode(video=0)))

    def test_codec_fallback(self):
        """Резервный кодек MPEG-4 сохраняет нерегулярные интервалы кадров."""
        path=self.area/"резерв.mp4"
        samples=[codec.sample(observation(ms)) for ms in (120,197,380,891,1290)]
        stop=threading.Event()
        codec._encode(path,samples,"skeleton",stop,"mpeg4")
        codec.validate(path,[0,77,260,771,1170],stop)

    def test_interrupted_rename(self):
        """После сбоя между переименованием и COMMIT очищается только файл с известной подписью."""
        key=self.db.record(self.run,observation(0,1))
        with self.db.db as c:
            c.execute("""INSERT INTO incident_media(incident_id,run_id,t0_ms,created_at,
                      storage_key,status,content) VALUES(?,?,0,?,?,?,?)""",
                      (key,self.run,time.time(),"a"*32,"encoding","original"))
            record=store.get(c,key)
            path=store.managed_path(c,record,create=True)
            path.write_bytes(b"synthetic-stage")
            unrelated=store.managed_path(c,record,shadow=True)
            unrelated.write_bytes(b"unrelated")
            c.execute("UPDATE incident_media SET file_sha256=? WHERE incident_id=?",(store.digest(path),key))
        self.db.close()
        self.db=journal.Journal(self.path)
        self.assertFalse(path.exists())
        self.assertEqual(unrelated.read_bytes(),b"unrelated")
        self.assertEqual(media.info(self.db,key)["status"],"error")


if __name__=="__main__":
    unittest.main()
