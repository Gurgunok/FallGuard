"""Приёмка Bot API в изоляции. Никаких реальных реквизитов и внешних адресатов."""
import io
from datetime import datetime, timedelta
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import camera_health
import incident_media as media
import incident_media_codec as codec
import notify
from telegram_control import COMMANDS, handle_update, outage, refresh_buttons, send_outage
from telegram_media import (delivery_states, media_ready, recover, send_media,
                         FAILED, SENT, READY, UNKNOWN)
from journal import Journal,save
from telegram_api import BotError, MockAPI, TelegramAPI

# Параметры для изолированных клиентов. Живой обмен запрещён и на уровне сокетов.
BOT=92042
OWNER=76042
G='e'*16
OTHER='b'*16


def command(i,text,uid=OWNER,chat=OWNER,kind='private'):
    return {'update_id':i,'message':{'chat':{'id':chat,'type':kind},'from':{'id':uid,'is_bot':False},'text':text}}


def callback(i,key,action='video',mid=1,uid=OWNER,chat=OWNER,gen=G):
    return {'update_id':i,'callback_query':{'id':str(i),'from':{'id':uid,'is_bot':False},
             'message':{'chat':{'type':'private','id':chat},'from':{'id':BOT,'is_bot':True},'message_id':mid},
             'data':f'fg:{gen}:{key}:{action}'}}


def body(t):
    return SimpleNamespace(ms=t,pose=True,original=np.full((72,96,3),[7,19,238],np.uint8),
                 points={11:(34,24,.98),12:(56,24,.99),23:(38,49,.97),24:(51,49,.98)})


class TelegramDeliveryTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket.connect','socket.create_connection','notify.environment',
                       'notify.WindowsVault.load','notify.WindowsVault.store','notify.WindowsVault.remove'):
            deny=patch(target,side_effect=AssertionError('Недопустимый внешний вызов'))
            mock=deny.start()
            self.addCleanup(deny.stop)
            self.addCleanup(mock.assert_not_called)
        folder=tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)/'test.sqlite3'
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)
        self.c=self.j.db
        self.api=MockAPI(bot=BOT)
        with self.c:
            save(self.c,generation=G,chat=OWNER,user=OWNER,bot=BOT,live=1,offset=0)
        self.j.service=Mock(ready=True)
        self.run=self.j.start('Не передавать имя',camera_index=2)
        self.rec=self.j.media

    def alert(self,n=1,t=5000,*,run=None):
        k=self.j.record(run or self.run,SimpleNamespace(event='alert',ms=t,incident=n))
        return k

    def prepare(self,video='off',photo=False,original=False,send_text=True,run=None):
        run=run or self.run
        media.configure(self.j,private=not original,
               local=('original' if original else 'skeleton') if video!='off' else 'off',
               video=video,photo=photo,remote='original' if original else 'skeleton',
               consent_local=original,consent_remote=original)
        if video!='off':
            for t in range(0,5000,100):self.rec.feed(run,body(t))
        key=self.alert(run=run)
        self.rec.feed(run,body(5000),[(key,5000)])
        if send_text:self.assertTrue(notify.send_one(self.c,G,self.api))
        if video!='off':
            for t in range(5100,15001,100):self.rec.feed(run,body(t))
        self.assertTrue(self.rec.wait(timeout=10))
        return key

    def test_six_commands_private_only(self):
        for i,cmd in enumerate(COMMANDS):
            for bad in [dict(uid=OWNER+1),dict(chat=OWNER+1),dict(kind='group')]:
                self.assertFalse(handle_update(self.c,G,command(i*10+len(bad)+self.counter(),cmd,**bad),self.api))
            self.assertFalse(handle_update(self.c,OTHER,command(50+i,cmd),self.api))
        self.assertEqual(self.api.calls,[])
        for i,cmd in enumerate(COMMANDS):
            msg=command(100+i,cmd)
            self.assertTrue(handle_update(self.c,G,msg,self.api))
            self.assertFalse(handle_update(self.c,G,msg,self.api))
        self.assertEqual(len(self.api.calls),6)
        for method,args in self.api.calls:
            self.assertEqual(method,'sendMessage')
            self.assertEqual(args['chat_id'],OWNER)
            self.assertNotIn('Не передавать имя',args['text'])
        self.assertIn('нет происшествий',self.api.calls[3][1]['text'])
        self.assertIn('нет',self.api.calls[5][1]['text'])
        self.assertFalse(handle_update(self.c,G,command(107,'/start'),self.api))
        self.assertFalse(handle_update(self.c,G,command(108,'/video 55'),self.api))
        self.assertFalse(handle_update(self.c,G,command(109,'/cameras start'),self.api))
        self.assertEqual(len(self.api.calls),6)

    def counter(self):
        k=getattr(self,'_i',0)
        self._i=k+1
        return k

    def test_command_source_filter_and_stats(self):
        ids=[self.alert(n,t=1000*n) for n in range(1,8)]
        with self.c:
            self.c.execute("UPDATE incidents SET created=? WHERE id=?",
                ((datetime.now().astimezone()-timedelta(days=2)).isoformat(),ids[0]))
            self.c.execute("UPDATE notifications SET generation=? WHERE incident_id=?",(OTHER,ids[1]))
        self.j.mark(ids[-1],'resolved')
        self.j.mark(ids[-2],'ack')
        self.j.test_alert(local=True)
        self.j.test_alert()
        notify.permissions(self.j,True,True)
        self.alert(run=self.j.start('Скрытая демонстрация',origin='demo'))
        for i,cmd in enumerate(('/status','/history','/stats','/last')):
            self.assertTrue(handle_update(self.c,G,command(i,cmd),self.api))
        results=[a['text'] for _,a in self.api.calls]
        self.assertIn('без решения: 4',results[0])
        self.assertEqual(results[1].count('Доставка:'),5)
        self.assertIn('происшествий: 5',results[2])
        self.assertIn('Помощь оказана: 1',results[2])
        self.assertIn(f'№ {ids[-1]}',results[3])
        self.assertNotIn('демонстрация',str(results))
        notify.permissions(self.j,False,False)
        self.assertTrue(handle_update(self.c,G,command(90,'/history'),self.api))
        self.assertNotIn('Доставка:',self.api.calls[-1][1]['text'])

    def test_freshness_stale_clock(self):
        tick=[0.]
        h=camera_health.Health(clock=lambda:tick[0])
        camera_health.register(self.c,h,self.run)
        self.addCleanup(h.stop)
        h.start()
        h.frame()
        handle_update(self.c,G,command(1,'/status'),self.api)
        self.assertIn('наблюдение активно',self.api.calls[-1][1]['text'])
        tick[0]+=6.
        for i,cmd in enumerate(['/status','/cameras'],2):
            handle_update(self.c,G,command(i,cmd),self.api)
            self.assertNotIn('наблюдение активно',self.api.calls[-1][1]['text'])
            self.assertIn('прервано',self.api.calls[-1][1]['text'])

    def test_decision_once_across_messages(self):
        key=self.alert()
        self.j.record(self.run,SimpleNamespace(event='recovered',ms=7100,incident=1))
        with self.c:self.c.execute("UPDATE notifications SET created='2026-12-24T11:01:02+03:00' WHERE code='recovered'")
        for _ in range(2):self.assertTrue(notify.send_one(self.c,G,self.api))
        first,second=[p['text'] for _,p in self.api.calls]
        self.assertNotIn('Обновление:',first)
        self.assertIn('Обновление:',second)
        self.assertEqual(first.splitlines()[2],second.splitlines()[2])
        self.assertIsNone(self.j.entries()[0]['mark'])
        self.assertTrue(handle_update(self.c,G,callback(1,key,'ack',1),self.api))
        self.assertFalse(handle_update(self.c,G,callback(2,key,'ack',2),self.api))
        self.assertEqual([r['code'] for r in self.j.history(key)],['alert','recovered','ack'])
        seen={}
        for _ in range(2):self.assertTrue(refresh_buttons(self.c,G,self.api,seen))
        self.assertFalse(refresh_buttons(self.c,G,self.api,seen))
        self.assertFalse(refresh_buttons(self.c,G,self.api,{}))
        edits=[item for method,item in self.api.calls if method=='editMessageReplyMarkup']
        self.assertEqual({q['message_id'] for q in edits},{1,2})
        for payload in edits:self.assertNotIn('Принять',str(payload))
        self.assertTrue(handle_update(self.c,G,callback(3,key,'resolved',2),self.api))
        self.assertFalse(handle_update(self.c,G,callback(4,key,'false',1),self.api))
        self.assertTrue(refresh_buttons(self.c,G,self.api,seen))
        self.assertEqual(self.api.calls[-1][1]['reply_markup']['inline_keyboard'],[])

    def test_default_no_media(self):
        key=self.prepare()
        self.assertFalse(notify.send_media(self.c,G,self.api,'photo'))
        self.assertFalse(notify.send_media(self.c,G,self.api,'video'))
        self.assertEqual(notify.delivery_states(self.c,key),{'photo':'Выкл.','video':'Выкл.'})
        self.assertEqual([m for m,_ in self.api.calls],['sendMessage'])
        self.assertFalse(list(self.path.parent.rglob('*.mp4')))

    def test_photo_only_without_storage(self):
        key=self.prepare(photo=True)
        self.assertTrue(send_media(self.c,G,self.api,'photo'))
        self.assertFalse(send_media(self.c,G,self.api,'photo'))
        self.assertEqual([m for m,_ in self.api.calls],['sendMessage','sendPhoto'])
        self.assertFalse(list(self.path.parent.rglob('*.mp4')))
        raw=self.api.calls[-1][1]['photo']
        view=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
        np.testing.assert_allclose(view[3,3],codec.BACKGROUND,atol=5)
        self.assertEqual(delivery_states(self.c,key)['photo'],SENT)
        self.assertFalse(media_ready(self.path,key,self.run,G,'photo',raw))

    def test_photo_missing_exact_t0(self):
        media.configure(self.j,photo=True)
        key=self.alert()
        self.rec.feed(self.run,body(5200),[(key,5000)])
        self.assertTrue(self.rec.wait())
        self.assertTrue(notify.send_one(self.c,G,self.api))
        self.assertFalse(send_media(self.c,G,self.api,'photo'))
        self.assertIn(FAILED,delivery_states(self.c,key)['photo'])
        self.assertEqual(len(self.api.calls),1)

    def test_only_one_opted_in_file_can_send_media(self):
        run=self.j.start('Тестовый файл.mp4',origin='demo',media_id='f'*64)
        notify.permissions(self.j,False,True)
        key=self.prepare('auto',True,run=run)
        for kind in ('photo','video'):
            self.assertTrue(send_media(self.c,G,self.api,kind))
        self.assertEqual([m for m,_ in self.api.calls],['sendMessage','sendPhoto','sendVideo'])
        for m,payload in self.api.calls:
            label=payload['text' if m=='sendMessage' else 'caption']
            self.assertTrue(label.startswith('ТЕСТ'))
            self.assertIn(f'Инцидент № {key}',label)
            self.assertNotIn('.mp4',label)
        second=self.alert(n=2,t=25000,run=run)
        self.assertEqual(self.j.notifications(second)[0]['channel'],'mock')
        notify.permissions(self.j,False,True)
        again=self.j.start('Другое имя.mp4',origin='upload',media_id='f'*64)
        repeated=self.alert(run=again)
        self.assertEqual(self.j.notifications(repeated)[0]['channel'],'mock')
        for origin in ('synthetic','test'):
            notify.permissions(self.j,False,True)
            key=self.alert(run=self.j.start('Симуляция',origin=origin))
            self.assertEqual(self.j.notifications(key)[0]['channel'],'mock')
            self.assertEqual(delivery_states(self.c,key),{'photo':'Выкл.','video':'Выкл.'})
        self.assertFalse(notify.send_one(self.c,G,self.api))
        self.assertEqual(len(self.api.calls),3)

    def test_restart_cannot_resume_demo(self):
        notify.permissions(self.j,False,True)
        run=self.j.start('Пример.mp4',origin='demo')
        key=self.prepare('off',True,send_text=False,run=run)
        recover(self.c,G)
        self.assertEqual(self.j.notifications(key)[0]['status'],'Отменено')
        self.assertFalse(notify.send_one(self.c,G,self.api))
        self.assertFalse(send_media(self.c,G,self.api,'photo'))
        self.assertEqual(self.api.calls,[])

    def test_request_authorization_and_repetition(self):
        key=self.prepare('request')
        self.assertEqual(delivery_states(self.c,key)['video'],READY)
        self.assertTrue(refresh_buttons(self.c,G,self.api,{}))
        self.assertIn('Просмотреть запись',str(self.api.calls[-1][1]))
        self.assertFalse(send_media(self.c,G,self.api,'video'))
        for i,bad in enumerate([{'uid':5},{'chat':98},{'gen':OTHER},{'mid':209}],1):
            self.assertFalse(handle_update(self.c,G,callback(i,key,**bad),self.api))
        self.assertFalse(handle_update(self.c,G,callback(8,key+1),self.api))
        self.assertFalse(send_media(self.c,G,self.api,'video'))
        self.assertTrue(handle_update(self.c,G,callback(10,key),self.api))
        self.assertFalse(handle_update(self.c,G,callback(11,key),self.api))
        self.assertTrue(send_media(self.c,G,self.api,'video'))
        self.assertFalse(handle_update(self.c,G,callback(12,key),self.api))
        self.assertFalse(send_media(self.c,G,self.api,'video'))
        sent=[p for m,p in self.api.calls if m=='sendVideo']
        self.assertEqual(len(sent),1)
        self.assertEqual(sent[0]['video'][4:8],b'ftyp')
        self.assertNotIn(str(self.path.parent),sent[0]['caption'])

    def test_automatic_video_and_photo_prioritize_text(self):
        key=self.prepare('auto',True,send_text=False)
        for kind in ('video','photo'):self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual(self.api.calls,[])
        self.assertTrue(notify.send_one(self.c,G,self.api))
        for kind in ('photo','video'):
            self.assertTrue(send_media(self.c,G,self.api,kind))
            self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual([m for m,_ in self.api.calls],['sendMessage','sendPhoto','sendVideo'])
        self.assertEqual(delivery_states(self.c,key),{'photo':SENT,'video':SENT})

    def test_denied_on_generation_change(self):
        key=self.prepare('auto',True)
        with self.c:save(self.c,generation=OTHER)
        for kind in ('photo','video'):
            self.assertFalse(send_media(self.c,G,self.api,kind))
            self.assertFalse(send_media(self.c,OTHER,self.api,kind))
        self.assertEqual(len(self.api.calls),1)
        self.assertNotEqual(delivery_states(self.c,key)['photo'],SENT)

    def test_deny_replaced_user_before_http(self):
        key=self.prepare('auto',True)
        with self.c:save(self.c,user=OWNER+1,chat=OWNER+1)
        for kind in ('photo','video'):self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual(len(self.api.calls),1)

    def test_revoke_original_after_ready(self):
        key=self.prepare('auto',True,original=True)
        media.configure(self.j,private=True)
        for kind in ('photo','video'):self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual(len(self.api.calls),1)
        self.assertIn('Отменено',delivery_states(self.c,key)['video'])
        self.assertIn('Отменено',delivery_states(self.c,key)['photo'])

    def test_unpair_cancels_pending(self):
        key=self.prepare('auto',True)
        notify.disconnect(self.j,vault=Mock())
        for kind in ('photo','video'):self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual(len(self.api.calls),1)
        self.assertNotEqual(delivery_states(self.c,key)['photo'],SENT)

    def test_original_local_private_remote(self):
        media.configure(self.j,private=False,local='original',consent_local=True,
                        photo=True,video='auto',remote='skeleton')
        for t in range(0,5000,100):self.rec.feed(self.run,body(t))
        key=self.alert()
        self.rec.feed(self.run,body(5000),[(key,5000)])
        for t in range(5100,15001,100):self.rec.feed(self.run,body(t))
        self.assertTrue(self.rec.wait(timeout=10))
        notify.send_one(self.c,G,self.api)
        for kind in ('photo','video'):self.assertTrue(send_media(self.c,G,self.api,kind))
        self.assertEqual(media.get(self.c,key)['content'],'original')
        self.assertEqual(media.get(self.c,key)['video_content'],'skeleton')
        import av
        with av.open(io.BytesIO(self.api.calls[-1][1]['video'])) as clip:
            pixels=next(clip.decode(video=0)).to_ndarray(format='bgr24')
            np.testing.assert_allclose(pixels[3,3],codec.BACKGROUND,atol=6)

    def test_timeout_and_restart(self):
        key=self.prepare('auto',True)
        self.api.errors=[BotError('unknown')]
        self.assertTrue(send_media(self.c,G,self.api,'photo'))
        self.assertIn(UNKNOWN,delivery_states(self.c,key)['photo'])
        recover(self.c,G)
        for kind in ('photo','video'):self.assertFalse(send_media(self.c,G,self.api,kind))
        self.assertEqual([m for m,_ in self.api.calls],['sendMessage','sendPhoto'])

    def test_expired_upload(self):
        key=self.prepare('auto',True)
        self.assertFalse(send_media(self.c,G,self.api,'video',clock=lambda:time.time()+900))
        self.assertIn('Истекло',delivery_states(self.c,key)['video'])
        self.assertEqual(len(self.api.calls),1)

    def test_expired_request_and_previous_keyboard(self):
        key=self.prepare('request')
        seen={}
        self.assertTrue(refresh_buttons(self.c,G,self.api,seen))
        self.assertIn('Просмотреть запись',str(self.api.calls[-1][1]))
        with self.c:
            self.c.execute("UPDATE incident_media SET expires_at=? WHERE incident_id=?",
                           (time.time()-1,key))
        self.assertIn('Истёк',delivery_states(self.c,key)['video'])
        self.assertTrue(refresh_buttons(self.c,G,self.api,seen))
        self.assertNotIn('Просмотреть запись',str(self.api.calls[-1][1]))
        self.assertFalse(handle_update(self.c,G,callback(1,key),self.api))
        self.assertIn('Истёк',self.api.calls[-1][1]['text'])
        self.assertFalse(send_media(self.c,G,self.api,'video'))

    def test_revoked_after_video_read(self):
        key=self.prepare('auto')
        previous=media.video_bytes
        def revoke(*args):
            payload=previous(*args)
            media.configure(self.j,video='off')
            return payload
        with patch('incident_media.video_bytes',side_effect=revoke):
            self.assertTrue(send_media(self.c,G,self.api,'video'))
        self.assertIn('Отменено',delivery_states(self.c,key)['video'])
        self.assertEqual(len(self.api.calls),1)

    def test_delete_on_request(self):
        key=self.prepare('request')
        media.delete(self.j,key,confirmed=True)
        self.assertFalse(handle_update(self.c,G,callback(1,key),self.api))
        self.assertIn('удалена',self.api.calls[-1][1]['text'])
        self.assertFalse(send_media(self.c,G,self.api,'video'))

    def test_oversize(self):
        key=self.prepare('auto')
        with patch('telegram_media.MAX_VIDEO',1):
            self.assertTrue(send_media(self.c,G,self.api,'video'))
        self.assertIn('большой',delivery_states(self.c,key)['video'])
        self.assertEqual(len(self.api.calls),1)

    def test_multipart_and_redirect_safety(self):
        fake=Mock(side_effect=lambda *a,**k:io.BytesIO(b'{"ok":true,"result":{"message_id":1}}'))
        api=TelegramAPI(str(BOT)+':'+secrets.token_hex(18),opener=fake)
        for method,key,data in [('sendPhoto','photo',b'\xff\xd8jpeg'),('sendVideo','video',b'0000ftypmock')]:
            api.call(method,chat_id=OWNER,caption='ТЕСТ',**{key:data})
            req=fake.call_args.args[0]
            self.assertIn('multipart/form-data',req.get_header('Content-type'))
            self.assertIn(data,req.data)
            self.assertIn('ТЕСТ'.encode(),req.data)
            with self.assertRaises(BotError):
                api.call(method,chat_id=OWNER,caption='ТЕСТ',**{key:'local/path'})
        self.assertEqual(fake.call_count,2)

    def test_outage_and_restoration_once(self):
        tick=[0.]
        h=camera_health.Health(clock=lambda:tick[0])
        camera_health.register(self.c,h,self.run)
        self.addCleanup(h.stop)
        h.start()
        h.frame()
        tick[0]=6.
        h.tick()
        key=camera_health.outage_event(self.j,self.run,'open',6)
        self.assertFalse(outage(self.j,key,self.run))
        self.assertTrue(send_outage(self.c,G,self.api))
        self.assertFalse(send_outage(self.c,G,self.api))
        for t in (6.2,6.6,6.9):
            tick[0]=t
            h.frame()
        camera_health.outage_event(self.j,self.run,'restored',6.9)
        self.assertFalse(outage(self.j,key,self.run,True,6.9))
        self.assertTrue(send_outage(self.c,G,self.api))
        self.assertFalse(send_outage(self.c,G,self.api))
        self.assertEqual(len(self.api.calls),2)
        self.assertIn('прервано',self.api.calls[0][1]['text'])
        self.assertIn('восстановлено',self.api.calls[1][1]['text'])
        self.assertFalse(self.j.entries())

    def test_outage_offline_stop(self):
        tick=[0.]
        h=camera_health.Health(clock=lambda:tick[0])
        camera_health.register(self.c,h,self.run)
        h.start()
        tick[0]=7.
        h.tick()
        camera_health.outage_event(self.j,self.run,'open',7)
        h.stop()
        camera_health.outage_event(self.j,self.run,'stopped',8)
        self.assertTrue(send_outage(self.c,G,self.api))
        self.assertFalse(self.api.calls)
        self.assertFalse(self.j.entries())

    def test_outage_expired_on_network_restore(self):
        tick=[0.]
        h=camera_health.Health(clock=lambda:tick[0])
        camera_health.register(self.c,h,self.run)
        self.addCleanup(h.stop)
        h.start()
        tick[0]=7.
        h.tick()
        camera_health.outage_event(self.j,self.run,'open',7)
        self.api.errors.append(BotError('network',2))
        self.assertTrue(send_outage(self.c,G,self.api))
        self.assertFalse(send_outage(self.c,G,self.api))
        self.assertEqual(self.c.execute('SELECT status FROM telegram_outages').fetchone()[0],'В очереди')
        self.assertTrue(send_outage(self.c,G,self.api,clock=lambda:time.time()+95))
        self.assertFalse(send_outage(self.c,G,self.api))
        self.assertEqual(self.c.execute('SELECT status FROM telegram_outages').fetchone()[0],'Истекло')
        self.assertEqual(len(self.api.calls),1)
        self.assertEqual(self.api.sent,0)

    def test_slow_video_does_not_hold_text(self):
        self._slow_media('sendVideo')

    def test_slow_photo_does_not_hold_text(self):
        self._slow_media('sendPhoto')

    def _slow_media(self,blocked):
        started=threading.Event()
        release=threading.Event()
        finish=threading.Event()
        api=self.api
        call=api.call
        def delayed(method,**params):
            if method==blocked:
                started.set()
                release.wait(timeout=8)
            answer=call(method,**params)
            if method=='sendMessage' and 'Инцидент № 2' in params['text']:
                finish.set()
            return answer
        api.call=delayed
        service=self.j.service=notify.Dispatcher(self.path,client=api)
        service.start()
        try:
            self.wait(lambda:service.ready)
            self.prepare('auto' if blocked=='sendVideo' else 'off',blocked=='sendPhoto',send_text=False)
            self.assertTrue(started.wait(timeout=4))
            self.alert(n=2,t=25000)
            self.assertTrue(finish.wait(timeout=3))
            self.assertFalse(release.is_set())
        finally:
            release.set()
            service.stop()
            service.worker.join(timeout=4)
        self.assertFalse(service.worker.is_alive())

    def wait(self,condition):
        for _ in range(120):
            if condition():return
            time.sleep(.025)
        self.fail('Фоновый обработчик не готов')


if __name__=='__main__':unittest.main()

