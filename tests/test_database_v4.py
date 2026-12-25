"""Испытания V4 только на временных SQLite. Доступ к секретам и сети исключён."""
import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "src"))
from journal import Journal, ORIGINS, ANNOTATIONS, _base_schema, connect, save, setting
from notify import handle_update, permissions, send_one
from telegram_api import MockAPI, Lease, BotError


def alarm(code="alert",t=100):
    return SimpleNamespace(event=code,ms=t,incident=1)


class TestStorage(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"аналитика.db"

    def test_from_v3_counts_and_isolation(self):
        """Перенос старых сеансов не делает их эксплуатационными измерениями."""
        old = connect(self.path)
        _base_schema(old)
        with old:
            for i,mode in enumerate(("file","camera","test"),1):
                old.execute("INSERT INTO runs(id,source,started,mode) VALUES(?,?,'2026-02-01',?)",(i,"Пример",mode))
                old.execute("INSERT INTO incidents VALUES(?,?,1,0,500,'inactive','ack','2026-02-01')",(i,i))
                old.execute("INSERT INTO history(incident_id,code,video_ms,created) VALUES(?,'alert',0,'2026-02-01')",(i,))
        old.close()
        for _ in range(2):
            with Journal(self.path,simulation=True) as db:
                self.assertEqual(setting(db.db,"storage_revision"),"4")
                self.assertEqual(db.stats("legacy")["total"],2)
                self.assertEqual(db.stats("test")["total"],1)
                self.assertEqual(db.stats("camera")["total"],0)
                self.assertEqual(len(db.history(1)),1)
                self.assertEqual(db.entries()[0]["lifecycle"],"ack")
                self.assertEqual(db.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_separate_filters_and_metrics(self):
        """Только камера в рабочей сводке, все группы доступны отдельно."""
        with Journal(self.path) as db:
            for origin in ("camera","demo","test","synthetic","upload"):
                run = db.start("Источник",0 if origin=="camera" else None,origin=origin)
                key = db.record(run,alarm())
                db.update_metrics(run,1500,20,15,20.)
                if origin=="camera":
                    db.mark(key,"ack")
                    db.update_metrics(run,1000,10,5,50.) # перемотка не уменьшает покрытие
            self.assertEqual(db.stats()["total"],5)
            self.assertEqual(db.stats("camera")["total"],1)
            self.assertEqual(db.stats("camera")["ack"],1)
            self.assertEqual(db.metrics(),dict(runs=1,frames=20,known=15,fps=20.,duration_ms=1500))
            self.assertEqual(len(db.entries(status="open",origin="demo")),1)
            export=self.path.with_suffix(".csv")
            self.assertEqual(db.export_csv(export,origin="camera"),1)
            with export.open(encoding="utf-8-sig") as file:
                row,=csv.DictReader(file,delimiter=";")
            self.assertEqual(row["Тип источника"],ORIGINS["camera"])
            self.assertEqual(row["Решение"],"Принято")
            with self.assertRaises(ValueError):
                db.entries(origin="недопустимо")
            with self.assertRaises(ValueError):
                db.entries(date="2026-02-30")

    def test_camera_simulated_origin(self):
        """Проверка с подставным драйвером не входит в статистику веб-камеры."""
        with Journal(self.path,simulation=True) as db:
            run=db.start("Камера",camera_index=0)
            db.record(run,alarm())
            self.assertEqual(db.entries()[0]["origin"],"test")
            self.assertEqual(db.stats("camera")["total"],0)
            self.assertIsNone(db.metrics()["fps"])

    def test_replay_survives_restart(self):
        """Повтор, переименование и открытие базы не дублируют историю и очередь."""
        for n in range(3):
            with Journal(self.path,simulation=True) as db:
                run=db.start(f"Разное имя {n}.mp4",origin="upload",media_id="f"*64)
                key=db.record(run,alarm())
                db.record(run,alarm("inactive",1500))
                db.record(run,alarm("recovered",2300))
                self.assertEqual(len(db.markers(run)),1)
                self.assertEqual(len(db.history(key)),3)
                self.assertEqual(len(db.notifications(key)),3)
                self.assertEqual(db.stats("upload")["total"],1)

    def test_missed_event_revision_export(self):
        """Пропуск на шкале — разметка без создания автоматического инцидента."""
        with Journal(self.path,simulation=True) as db:
            run=db.start("Файл",origin="upload",media_id="a"*64)
            a=db.annotate(run,340,"missed",note="Сверить")
            self.assertEqual(db.annotate(run,340,"missed",note="Сверить"),a)
            self.assertEqual(db.stats()["total"],0)
            self.assertEqual(db.markers(run),[])
            b=db.review_annotation(a,True)
            self.assertEqual(db.annotations(run)[0]["review"],"accepted")
            db.annotate(run,340,"kneeling",note="=1+2")
            self.assertEqual(db.annotations(run)[0]["review"],"pending")
            with self.assertRaises(ValueError):
                db.review_annotation(b,False)
            self.assertEqual(len(db.annotations(run,history=True)),3)
            out=self.path.with_suffix(".json")
            self.assertEqual(db.export_annotations(out),3)
            data=json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"],"fallguard.annotations/1")
            self.assertEqual([x["revision"] for x in data["annotations"]],[1,2,3])
            out=self.path.with_suffix(".csv")
            db.export_annotations(out,run)
            self.assertIn("'=1+2",out.read_text(encoding="utf-8-sig"))
            self.assertEqual(len(ANNOTATIONS),8)

    def test_annotations_isolated(self):
        """Нельзя приписать чужое происшествие или изменить прогноз разметкой."""
        with Journal(self.path,simulation=True) as db:
            run=db.start("Учебный пример",origin="demo")
            key=db.record(run,alarm())
            other=db.start("Проверка",origin="synthetic")
            with self.assertRaises(ValueError):
                db.annotate(other,100,"confirmed",incident_id=key)
            db.annotate(run,100,"false",incident_id=key)
            self.assertIsNone(db.entries()[0]["mark"])
            self.assertEqual(db.entries()[0]["state"],"alert")
            self.assertEqual(len(db.notifications(key)),1)


class TestOptIn(unittest.TestCase):
    def test_no_consent_no_network_no_credentials(self):
        """Обычный сеанс без согласия не запускает клиент и не читает хранилища."""
        with patch("notify.TelegramAPI") as transport, patch("notify.environment") as env, \
             patch("notify.WindowsVault.load") as vault, patch("notify.Dispatcher.start") as launch:
            with Journal(":memory:") as db:
                db.record(db.start("Камера",camera_index=1),alarm())
                db.test_alert(local=True)
                self.assertEqual(db.service_status(),"Имитация")
                self.assertTrue(all(x["delivery"]=="Имитация" for x in db.entries()))
            for spy in (transport, env, vault, launch):
                spy.assert_not_called()

    def test_repeat_and_test_origin_no_new_transport(self):
        """Удалённый тест нельзя продублировать тем же файлом или отправить из автотеста."""
        with Journal(":memory:") as db:
            with db.db:
                save(db.db,generation="a"*16,user=123,chat=123,bot=90001,live=0,offset=0)
            api=MockAPI()
            db.service=Mock(ready=True)
            for origin in ("demo","demo","upload","test"):
                permissions(db,True,True)
                run=db.start(origin,origin=origin,media_id="b"*64)
                db.record(run,alarm())
                send_one(db.db,"a"*16,api)
            self.assertEqual(api.sent,1)
            self.assertEqual(db.stats("camera")["total"],0)

    def test_callback_after_repair(self):
        """Ответ из прошлой привязки не обновляет решение или смещение новой."""
        with Journal(":memory:") as db:
            with db.db:
                save(db.db,generation="a"*16,user=123,chat=123,bot=90001,live=0,offset=0)
            api=MockAPI()
            db.service=Mock(ready=True)
            key=db.test_alert()
            send_one(db.db,"a"*16,api)
            update={"update_id":5,"callback_query":{"data":f"fg:{'a'*16}:{key}:ack", "id":"a",
                     "from":{"id":123,"is_bot":False},"message":{"chat":{"type":"private","id":123},
                     "from":{"id":90001,"is_bot":True},"message_id":1}}}
            with db.db:
                save(db.db,generation="b"*16)
            self.assertFalse(handle_update(db.db,"a"*16,update))
            self.assertEqual(setting(db.db,"offset"),"0")
            self.assertFalse(handle_update(db.db,"b"*16,update))
            self.assertIsNone(db.entries()[0]["mark"])


if __name__=="__main__":
    unittest.main()
