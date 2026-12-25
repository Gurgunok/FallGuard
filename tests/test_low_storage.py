"""Журнал, решения и уведомления о длительной позе. Изолированная БД, без сети и камеры."""
import csv
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import incident_media
import notify
from journal import Journal,connect,save,setting
from journal_low import LOW_MESSAGE
from posture import LowEpisodes
from telegram_api import BotError,MockAPI

GEN='d'*16
BOT=96643
OWNER=67643


def event(code='low',ms=30000,num=1,*,duration=30000,threshold=30000,demo=False):
    return SimpleNamespace(event=code,ms=ms,incident=num,low_ms=duration,
                           low_threshold_ms=threshold,low_demo=demo)


def sample(ms,angle=70):
    return SimpleNamespace(ms=ms,phase='normal',pose=None if angle is None else
                           SimpleNamespace(angle=angle,aspect=1.5 if angle>40 else .45),
                           quality=.93,trusted=True,features={},event=None,identity_changed=False,
                           fall_pending=False,incident=None,
                           original=np.full((72,96,3),[9,63,134],np.uint8),
                           points={11:(23,22,.95),12:(44,23,.94),23:(22,51,.93),24:(46,50,.92)})


def callback(update,key,message,action='ack',owner=OWNER):
    return {'update_id':update,'callback_query':{'id':str(update),'from':{'id':owner,'is_bot':False},
            'message':{'chat':{'type':'private','id':OWNER},'from':{'id':BOT,'is_bot':True},'message_id':message},
            'data':f'fg:{GEN}:{key}:{action}'}}


class TestLowStorage(unittest.TestCase):
    def setUp(self):
        for ref in ('socket.socket.connect','socket.create_connection','notify.environment',
                    'notify.WindowsVault.load','notify.WindowsVault.store','notify.WindowsVault.remove'):
            guard=patch(ref,side_effect=AssertionError('Внешнее обращение запрещено'))
            mock=guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        tmp=tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'synthetic.sqlite3'
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)
        self.c=self.j.db
        self.api=MockAPI(bot=BOT)
        with self.c:save(self.c,generation=GEN,chat=OWNER,user=OWNER,bot=BOT,live=1,offset=0)
        self.j.service=Mock(ready=True)
        self.run=self.j.start('Закрытое название',camera_index=2)

    def enable(self):
        return self.j.configure_low(outbound=True)

    def send(self):
        return notify.send_one(self.c,GEN,self.api)

    def command(self,i,name):
        self.assertTrue(notify.handle_update(self.c,GEN,{'update_id':i,
            'message':{'chat':{'id':OWNER,'type':'private'},
                       'from':{'id':OWNER,'is_bot':False},'text':name}},api=self.api))
        return self.api.calls[-1][1]['text']

    def test_timeline_default_local_and_stable_recovery(self):
        self.assertEqual(self.j.low_options(),dict(seconds=30,demo=False,outbound=False))
        tracker=LowEpisodes(self.j.low_options())
        emitted=[]
        for t in range(0,62001,100):
            angle=10 if 30300<=t<=30900 else 73
            item=tracker.apply(sample(t,angle))
            if item.event:
                emitted.append((item.ms,item.event,self.j.record(self.run,item)))
        self.assertEqual([(t,code) for t,code,_ in emitted],
                         [(30000,'low'),(30800,'recovered'),(61000,'low')])
        one,two,three=[key for _,_,key in emitted]
        self.assertEqual(one,two)
        self.assertNotEqual(one,three)
        self.assertEqual(len(self.j.entries(status='low')),2)
        self.assertEqual(self.j.stats('camera')['low'],2)
        self.assertEqual(self.j.stats('camera')['falls'],0)
        self.assertEqual(self.j.stats('camera')['open'],2)
        self.assertFalse(self.send())
        self.assertFalse(self.api.calls)
        self.assertIn('30 с',self.j.why(one))
        self.assertIn(LOW_MESSAGE,self.j.why(one))
        self.assertEqual(self.j.notifications(one)[0]['channel'],'mock')
        self.assertEqual(self.j.markers(self.run)[0]['kind'],'low')
        self.assertEqual(self.j.markers(self.run)[0]['low_at_ms'],30000)

    def test_threshold_controls_and_restart(self):
        for invalid in [True,5,9,301,30.5]:
            with self.assertRaises(ValueError):
                self.j.configure_low(seconds=invalid)
        opts=self.j.configure_low(seconds=42,demo=True,outbound=True)
        self.assertEqual(opts,dict(seconds=42,demo=True,outbound=True))
        tracker=LowEpisodes(opts)
        for t in range(0,5001,100):
            r=tracker.apply(sample(t))
        key=self.j.record(self.run,r)
        self.assertEqual(self.j.entries()[0]['low_threshold_ms'],5000)
        self.assertEqual(self.j.notifications(key)[0]['channel'],'mock')
        self.assertFalse(self.send())
        reopened=Journal(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.low_options(),dict(seconds=42,demo=False,outbound=True))
        self.assertEqual(reopened.record(self.run,r),key)
        self.assertEqual(len(reopened.history(key)),1)
        self.assertFalse(notify.send_one(reopened.db,GEN,self.api))
        with Journal(':memory:',simulation=True) as isolated:
            with self.assertRaises(ValueError):isolated.configure_low(outbound=True)
        with Journal(':memory:') as unpaired:
            with self.assertRaises(ValueError):unpaired.configure_low(outbound=True)

    def test_unknown_time_and_short_gap_not_counted(self):
        tracker=LowEpisodes(self.enable())
        rows=[]
        for t in range(0,30701,100):
            r=tracker.apply(sample(t,None if 1300<=t<=1500 else 75))
            if r.event:rows.append(self.j.record(self.run,r))
        self.assertEqual(len(rows),1)
        self.assertEqual(self.j.entries()[0]['low_at_ms'],30400)
        self.assertEqual(self.j.entries()[0]['low_ms'],30000)
        self.assertTrue(self.send())
        self.assertFalse(self.send())

    def test_invalid_threshold_rolls_back_incident(self):
        self.enable()
        for row in [event(duration=29999),event(duration=5000,threshold=5000),
                    event(duration=31000,threshold=30000,demo=True)]:
            with self.assertRaises(ValueError):
                self.j.record(self.run,row)
        self.assertFalse(self.j.entries())
        self.assertFalse(self.send())

    def test_one_warning_and_two_distinct_active_episodes(self):
        self.enable()
        key=self.j.record(self.run,event())
        for t in (30100,35000,60000):
            self.assertEqual(self.j.record(self.run,event(ms=t)),key)
        self.assertTrue(self.send())
        self.assertFalse(self.send())
        payload=self.api.calls[0][1]
        self.assertIn(LOW_MESSAGE,payload['text'])
        self.assertIn('30 с',payload['text'])
        self.assertIn('Камера № 2',payload['text'])
        self.assertNotIn('Закрытое название',payload['text'])
        self.assertNotIn('падение',payload['text'])
        self.assertEqual(len(payload['reply_markup']['inline_keyboard']),3)
        self.j.record(self.run,event('recovered',61000))
        self.assertFalse(self.send())
        second=self.j.record(self.run,event(ms=94000,num=2))
        self.assertNotEqual(second,key)
        self.assertTrue(self.send())
        self.assertEqual(self.j.stats('camera')['open'],2)
        self.assertEqual(self.api.sent,2)

    def test_callback_idempotent_and_owner_only(self):
        self.enable()
        key=self.j.record(self.run,event())
        self.send()
        self.assertFalse(notify.handle_update(self.c,GEN,callback(1,key,1,owner=5)))
        self.assertFalse(notify.handle_update(self.c,GEN,callback(2,key,1,'video')))
        self.assertTrue(notify.handle_update(self.c,GEN,callback(3,key,1)))
        self.assertFalse(notify.handle_update(self.c,GEN,callback(4,key,1)))
        self.assertTrue(notify.handle_update(self.c,GEN,callback(5,key,1,'false')))
        self.assertFalse(notify.handle_update(self.c,GEN,callback(6,key,1,'resolved')))
        self.assertEqual([x['code'] for x in self.j.history(key)],['low','ack','false'])
        self.assertTrue(notify.refresh_buttons(self.c,GEN,self.api,{}))
        self.assertEqual(self.api.calls[-1][1]['reply_markup']['inline_keyboard'],[])
        self.assertFalse(notify.refresh_buttons(self.c,GEN,self.api,{}))

    def test_existing_fall_low_adds_history_without_delivery(self):
        self.enable()
        new=[]
        k=self.j.record(self.run,event('alert',1100),new_alerts=new)
        self.assertTrue(self.send())
        self.j.record(self.run,event('inactive',2600),new_alerts=new)
        self.assertTrue(self.send())
        for _ in range(2):
            self.assertEqual(self.j.record(self.run,event(ms=32000),new_alerts=new),k)
        self.assertFalse(self.send())
        self.assertEqual(new,[(k,1100)])
        self.assertEqual([r['code'] for r in self.j.history(k)],['alert','inactive','low'])
        self.assertEqual([r['code'] for r in self.j.notifications(k)],['alert','inactive'])
        row=self.j.entries()[0]
        self.assertEqual((row['kind'],row['state'],row['first_ms'],row['low_at_ms']),('alert','inactive',1100,32000))
        self.assertEqual(self.j.stats('camera')['falls'],1)
        self.assertEqual(self.j.stats('camera')['low'],0)

    def test_low_to_fall_uses_fall_frame_and_new_review(self):
        self.enable()
        incident_media.configure(self.j,private=True,local='skeleton',video='request',photo=True)
        new=[]
        k=self.j.record(self.run,event(),new_alerts=new)
        self.assertEqual(new,[])
        self.assertTrue(self.send())
        self.assertTrue(notify.handle_update(self.c,GEN,callback(1,k,1,'false')))
        self.assertEqual(notify.delivery_states(self.c,k),dict(photo='Выкл.',video='Выкл.'))
        self.assertEqual(k,self.j.record(self.run,event('alert',32300),new_alerts=new))
        self.assertEqual(new,[(k,32300)])
        self.assertTrue(self.send())
        self.assertIn('Возможное падение',self.api.calls[-1][1]['text'])
        self.assertFalse(self.send())
        self.assertIsNone(self.j.entries()[0]['mark'])
        self.assertFalse(notify.handle_update(self.c,GEN,callback(2,k,1,'resolved')))
        self.assertTrue(notify.handle_update(self.c,GEN,callback(3,k,2,'ack')))
        self.assertTrue(notify.refresh_buttons(self.c,GEN,self.api,{}))
        self.assertTrue(notify.refresh_buttons(self.c,GEN,self.api,{}))
        old=[args for method,args in self.api.calls if method=='editMessageReplyMarkup' and args['message_id']==1]
        self.assertEqual(old[-1]['reply_markup']['inline_keyboard'],[])
        self.assertEqual([r['code'] for r in self.j.history(k)],['low','false','alert','ack'])
        row=self.j.entries()[0]
        self.assertEqual((row['first_ms'],row['low_at_ms'],row['kind']),(32300,30000,'alert'))
        self.assertEqual(len(self.j.entries(status='low')),0)
        self.j.media.feed(self.run,sample(32300),new)
        self.assertTrue(self.j.media.wait())
        self.assertEqual(incident_media.get(self.c,k)['t0_ms'],32300)
        self.assertTrue(notify.send_media(self.c,GEN,self.api,'photo'))
        self.assertFalse(notify.send_media(self.c,GEN,self.api,'photo'))
        self.assertEqual(notify.delivery_states(self.c,k)['video'],'Подготовка')
        self.assertEqual(self.j.record(self.run,event('alert',32500),new_alerts=new),k)
        self.assertEqual(new,[(k,32300)])
        self.assertFalse(self.send())

    def test_low_priority_cancelled_by_escalation_or_revocation(self):
        self.enable()
        k=self.j.record(self.run,event())
        self.j.record(self.run,event('alert',31000))
        self.assertTrue(self.send())
        self.assertFalse(self.send())
        self.assertEqual([r['status'] for r in self.j.notifications(k)],['Отменено','Принято API'])
        self.assertIn('Возможное падение',self.api.calls[0][1]['text'])
        k2=self.j.record(self.run,event(ms=65000,num=2))
        self.j.configure_low(outbound=False)
        self.enable()
        self.assertFalse(self.send())
        self.assertEqual(self.j.notifications(k2)[0]['status'],'Отменено')

    def test_live_and_binding_controls(self):
        self.enable()
        notify.permissions(self.j,False,False)
        self.j.record(self.run,event())
        self.assertFalse(self.send())
        notify.permissions(self.j,True,False)
        self.assertFalse(self.send())
        key=self.j.record(self.run,event(ms=63000,num=2))
        notify.disconnect(self.j,vault=Mock())
        self.assertFalse(self.j.low_options()['outbound'])
        self.assertEqual(self.j.notifications(key)[0]['status'],'Отменено')
        self.assertFalse(self.send())
        self.assertFalse(self.api.calls)

    def test_explicit_file_single_and_replay(self):
        self.enable()
        run=self.j.start('Демонстрация.mp4',origin='demo',media_id='f'*64)
        self.j.record(run,event(ms=30000,num=1))
        self.assertFalse(self.send())
        notify.permissions(self.j,True,True)
        self.j.record(run,event(ms=64000,num=2))
        self.assertTrue(self.send())
        self.j.record(run,event('alert',65000,2))
        self.assertTrue(self.send())
        for _,payload in self.api.calls:
            self.assertIn('ТЕСТ',payload['text'])
            self.assertNotIn('.mp4',payload['text'])
        self.assertEqual(self.api.sent,2)
        notify.permissions(self.j,True,True)
        self.j.record(run,event(ms=64000,num=2),local=True)
        again=self.j.start('Другое имя.mp4',origin='upload',media_id='f'*64)
        self.j.record(again,event(ms=64000,num=2))
        self.assertFalse(self.send())
        self.assertEqual(self.api.sent,2)

    def test_independent_counts_command_and_export(self):
        self.enable()
        low=self.j.record(self.run,event())
        self.assertTrue(self.send())
        self.j.mark(low,'false')
        self.j.record(self.run,event('alert',34500,2))
        self.assertTrue(self.send())
        text=self.command(1,'/stats')
        self.assertIn('происшествий: 2',text)
        self.assertIn('Возможных падений: 1',text)
        self.assertIn('без сигнала о падении: 1',text)
        self.assertIn('Длительная низкая поза',self.command(2,'/history'))
        self.j.configure_low(outbound=False)
        self.assertNotIn('Длительная низкая поза',self.command(3,'/history'))
        path=self.path.with_suffix('.csv')
        self.assertEqual(self.j.export_csv(path,status='low'),1)
        with path.open(encoding='utf-8-sig',newline='') as stream:
            exported,=csv.DictReader(stream,delimiter=';')
        self.assertEqual(exported['Тип события'],'Длительная низкая поза')
        self.assertEqual(exported['Длительность низкой позы, мс'],'30000')
        self.assertEqual(exported['Порог, мс'],'30000')
        self.assertEqual(exported['Решение'],'Ложная тревога')

    def test_unknown_result_cannot_duplicate_after_restart(self):
        self.enable()
        key=self.j.record(self.run,event())
        self.api.errors.append(BotError('unknown'))
        self.assertTrue(self.send())
        notify.recover(self.c,GEN)
        self.assertEqual(self.j.record(self.run,event(ms=31000)),key)
        self.assertFalse(self.send())
        self.assertEqual(len(self.api.calls),1)
        self.assertEqual(self.j.notifications(key)[0]['status'],'Нет ответа API')

    def test_slow_warning_does_not_block_escalation(self):
        self.enable()
        entered,release,accepted=threading.Event(),threading.Event(),threading.Event()
        original=self.api.call
        def delayed(method,**params):
            text=params.get('text','')
            if LOW_MESSAGE in text:
                entered.set()
                release.wait(timeout=8)
            reply=original(method,**params)
            if 'Возможное падение' in text:accepted.set()
            return reply
        self.api.call=delayed
        d=self.j.service=notify.Dispatcher(self.path,client=self.api)
        d.start()
        try:
            until=time.monotonic()+4
            while not d.ready and time.monotonic()<until:time.sleep(.01)
            self.assertTrue(d.ready)
            k=self.j.record(self.run,event())
            self.assertTrue(entered.wait(timeout=4))
            self.assertEqual(k,self.j.record(self.run,event('alert',31000)))
            self.assertTrue(accepted.wait(timeout=3))
            self.assertFalse(release.is_set())
        finally:
            release.set()
            d.stop()
            d.worker.join(timeout=4)
        self.assertFalse(d.worker.is_alive())

    def old_queue(self,path):
        with Journal(path,simulation=True) as old:
            c=old.db
            with c:
                sql=c.execute("SELECT sql FROM sqlite_master WHERE name='notifications'").fetchone()[0]
                c.execute("DROP TABLE notifications")
                c.execute(sql.replace(",'low')",")"))
                c.execute("CREATE INDEX ix_notify_due ON notifications(generation,status,retry_at)")
                c.execute("DROP TABLE low_episodes")
                c.execute("DELETE FROM settings WHERE key='posture_revision'")
                save(c,generation=GEN,chat=OWNER,user=OWNER,bot=BOT,live=1,offset=10)
                c.execute("""INSERT INTO runs(id,source,started,origin) VALUES(3,'Источник','2026-01-01','upload')""")
                c.execute("""INSERT INTO incidents VALUES(89,3,7,1600,2200,'inactive','ack','2026-01-01')""")
                c.execute("""INSERT INTO notifications VALUES(7,89,'alert','telegram',?,
                           '2026-01-01','Принято API',1,12,100,98,'')""",(GEN,))
                c.execute("INSERT INTO telegram_keyboards VALUES(7,'ack/0/1')")
            return [tuple(r) for r in c.execute('SELECT * FROM notifications')]

    def test_queue_migration_keeps_ids_keyboard_and_binding(self):
        path=self.path.parent/'prior.sqlite3'
        before=self.old_queue(path)
        for _ in range(2):
            with Journal(path,simulation=True) as db:
                self.assertEqual([tuple(r) for r in db.notifications(89)],before)
                self.assertEqual(tuple(db.db.execute('SELECT * FROM telegram_keyboards').fetchone()),(7,'ack/0/1'))
                self.assertEqual(setting(db.db,'generation'),GEN)
                self.assertEqual(setting(db.db,'offset'),'10')
                self.assertFalse(db.db.execute('PRAGMA foreign_key_check').fetchall())
                self.assertEqual(db.db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                k=db.record(db.start('Тест',origin='demo'),event())
                self.assertEqual(db.notifications(k)[0]['code'],'low')

    def test_queue_migration_rollback_on_collision(self):
        path=self.path.parent/'conflict.sqlite3'
        before=self.old_queue(path)
        c=connect(path)
        self.addCleanup(c.close)
        with c:c.execute("CREATE TABLE notifications_extended(id INTEGER PRIMARY KEY)")
        with self.assertRaises(sqlite3.OperationalError):
            Journal(path,simulation=True)
        self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM notifications')],before)
        self.assertEqual(tuple(c.execute('SELECT * FROM telegram_keyboards').fetchone()),(7,'ack/0/1'))
        self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())


if __name__=="__main__":
    unittest.main()
