"""Приёмка на координатах, фиктивных часах и изолированных профилях."""
import sys
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace as NS
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from test_motion import skel,samples
from camera_health import Health,register,outage_event,runtime_status
from continuity import Observations,body,unusual
from live_control import supervised
from journal import Journal
from skeleton import render
import camera


class TrackingTests(unittest.TestCase):
    def test_raise_arms_walk_in_crop_and_reacquire(self):
        d=Observations()
        for i in range(160):
            a=skel(0)
            for k,sign in enumerate((-1,1)):
                for j,dx in ((13,64),(15,125)):
                    a[j+k]=260+dx*sign,100+(60*np.sin(i) if 30<i<90 else 0),.99
            if i<10 or 90<i<105:a[:]=0
            if 115<i<120:a[11,2]=.04
            r=d.step(i*80,a,extra=True,score=1.,eligible=True)
            self.assertIsNone(r.event)
        self.assertEqual(r.phase,'normal')
        self.assertLessEqual(len(d.buffer),80)
        self.assertLessEqual(r.ms-d.buffer[0]['t'],5000)

    def test_rapid_fall_open_recovered_rearm(self):
        with Journal(':memory:',simulation=True) as db:
            run=db.start('Тест',origin='test')
            rows=samples(400)+[(t,skel(max(0,(3200-t)/800))) for t in range(2500,4000,100)]+[(4000+t,a) for t,a in samples()]
            d=Observations()
            signals=[]
            for t,a in rows:
                r=d.step(t,a)
                if r.event:
                    signals.append((r.event,db.record(run,r),t))
                    db.record(run,r)
            self.assertEqual([(k,i) for k,i,t in signals],
                          [('alert',1),('inactive',1),('recovered',1),('alert',2),('inactive',2)])
            self.assertLessEqual(signals[0][2],700)
            self.assertEqual(len(db.entries(status="open")),2)
            self.assertEqual(len(db.history(1)),3)
            why=db.why(1)
            for label in ('Сеанс № 1','Тест','Правила движения','угол','Спуск','Качество'):
                self.assertIn(label.lower(),why.lower())
            snap=json.loads(db.db.execute('SELECT data FROM evidence_reason WHERE incident_id=1').fetchone()[0])
            self.assertEqual(snap['history'][-1]['t'],signals[0][2])
            self.assertFalse(set(snap).intersection({'original','points','frame','recipient'}))

    def test_temporal_explanation_and_absent_evidence(self):
        with Journal(':memory:',simulation=True) as db:
            run=db.start('Схема')
            d=Observations()
            r=next(r for r in (d.step(t,a,extra=True,score=.985,eligible=True) for t,a in samples()) if r.event)
            key=db.record(run,r)
            self.assertIn('0,9850 при пороге 0,97',db.why(key))
            key2=db.record(run,NS(ms=3000,event='alert',incident=2))
            self.assertIn('недоступны',db.why(key2))

    def test_jump_after_missing_no_recovery_or_false_stillness(self):
        d=Observations()
        for t,a in samples()[:11]:d.step(t,a)
        self.assertTrue(d.active)
        other=skel(0)
        other[:,0]-=245
        for t in range(1100,4300,100):
            r=d.step(t,np.zeros_like(other) if t<2000 else other,extra=True)
            self.assertIsNone(r.event)
            self.assertFalse(r.trusted)
            self.assertTrue(d.active)
        self.assertEqual(r.posture,'Отслеживание потеряно')
        # Второй оценщик подтверждает другую область. Номер инцидента не используется повторно.
        for t in range(4300,5100,100):
            r=d.step(t,other,other=other)
            self.assertIsNone(r.event)
        self.assertTrue(r.trusted)
        self.assertFalse(d.active)
        alarms=[]
        for t,a in samples():
            a[:,0]-=245
            r=d.step(t+5100,a)
            if r.event=='alert':alarms.append(r.incident)
        self.assertEqual(alarms,[2])

    def test_scale_and_limb_outliers(self):
        a=skel(0)
        b=a.copy()
        b[:,:2]*=4
        self.assertIn('масштаба',unusual(body(10,a),body(90,b)))
        b=skel(.8)
        b[:,1]-=185
        for i,j in [(23,25),(24,26),(25,27),(26,28)]:b[j]=b[i]
        self.assertIn('геометрия',unusual(body(10,a),body(90,b)))

    def test_current_colour(self):
        d=Observations()
        a=skel(0)
        pts={i:row for i,row in enumerate(a) if row[2]}
        r=render(d.step(0,a),np.zeros((384,512,3),np.uint8),pts,True)
        self.assertEqual(tuple(r.skeleton[100,260]),(150,200,0))
        r=render(d.step(100,np.zeros_like(a)),r.original,pts,True)
        self.assertTrue(np.all(r.skeleton==(37,23,11)))

    def test_recent_window_real_denominator(self):
        from ui_jobs import Session
        jobs=Mock()
        s=Session(jobs,'camera',0,check=True)
        for i in range(101):
            s._show(NS(ms=i*100,pose=object() if i>=95 else None),[])
            s.free.release()
        self.assertEqual((s.recent_known,s.recent_n),(6,51))
        self.assertEqual(Session(jobs,'camera',0).recent_n,0)


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.log=[]
        self.h=Health(clock=lambda:self.now,on_change=lambda s,e,t:self.log.append((e,t)) if e else None)
        self.stop=threading.Event()

    def test_no_pose_independent_gap_frozen_stable_stop(self):
        with Journal(':memory:',simulation=True) as db:
            run=db.start('Источник',0)
            register(db.db,self.h,run)
            self.h.start()
            for i in range(100):
                self.now=i/10
                self.h.frame()
            self.assertEqual(self.h.state,'live')
            self.now+=1.2
            self.assertEqual(runtime_status(db.db)['state'],'gap')
            self.h.tick()
            self.h.frame()
            self.assertEqual(self.log,[])
            self.now+=5.1
            self.h.tick()
            self.now+=4
            self.h.tick()
            self.assertEqual(self.h.state,'disconnected')
            for i in range(3):
                self.now+=.2
                self.h.frame()
            self.assertEqual(self.h.state,'live')
            self.h.stop()
            self.now+=15
            self.h.tick()
            self.assertEqual([v for v,_ in self.log],['open','restored'])
            self.assertEqual(runtime_status(db.db)['state'],'stopped')
            self.assertAlmostEqual(self.log[-1][1],9.7)

    def test_injected_unplug_reconnect_same_device(self):
        indices=[]
        def source(index,token):
            indices.append(index)
            if len(indices)==1:
                yield NS(incident=1,ms=0)
                self.now+=5.1
                raise RuntimeError(camera.LOST)
            for i in range(4):
                self.now+=.18
                yield NS(incident=1,ms=i*180)
            self.stop.set()
        with patch('camera.resolve',side_effect=[(1,700),(2,700)]) as resolve:
            items=list(supervised(1,self.stop,self.h,source=source,auto=True,device_id='test',
                                  delays=(0,),clock=lambda:self.now))
        self.assertEqual(indices,[1,2])
        self.assertTrue(all(call.args==('test',) for call in resolve.call_args_list))
        self.assertEqual([x.incident for x in items],[1,2,2,2,2])
        self.assertGreater(items[1].ms,5000)
        self.assertEqual([v for v,_ in self.log],['open','restored'])

    def test_never_retry_manual_no_substitution(self):
        def source(index,token):
            self.now+=6
            raise RuntimeError(camera.NO_CAMERA)
            yield
        src=Mock(side_effect=source)
        with self.assertRaises(RuntimeError):
            list(supervised(1,self.stop,self.h,source=src,auto=True,delays=(0,0)))
        self.assertEqual(src.call_count,1)
        self.assertEqual(self.log,[('open',6.)])
        self.assertEqual(self.h.state,'disconnected')
        device=camera.DeviceName('Устройство',2,'a',700)
        for catalog in [[],[device,device],['Устройство']]:
            with self.assertRaises(RuntimeError):camera.resolve('a',catalog)
        self.assertEqual(camera.resolve('a',[device]),(2,700))

    def test_retries_bounded_failed_start(self):
        def source(index,token):
            self.now+=6
            raise RuntimeError(camera.NO_CAMERA)
            yield
        src=Mock(side_effect=source)
        with patch('camera.resolve',return_value=(0,700)),self.assertRaises(RuntimeError):
            list(supervised(0,self.stop,self.h,source=src,device_id='id',auto=True,delays=(0,0,0)))
        self.assertEqual(src.call_count,4)
        self.assertEqual(self.log,[('open',6.)])

    def test_cancel_manual_stop(self):
        def source(index,token):
            yield NS(ms=0,incident=0)
            self.stop.set()
        list(supervised(0,self.stop,self.h,source=source,auto=True))
        self.assertEqual((self.h.state,self.log),('stopped',[]))
        from cli import camera_stream
        def fake(index,token,model):
            yield NS(ms=0,incident=0)
        with Journal(':memory:',simulation=True) as db,patch('camera.live',new=fake):
            r=db.start('Тест консоли',0)
            stream=camera_stream(db,r,0,threading.Event(),Path("dummy.task"))
            self.assertEqual(next(stream).ms,0)
            self.assertEqual(runtime_status(db.db)['state'],'live')
            stream.close()
            self.assertEqual(runtime_status(db.db)['state'],'stopped')
            self.assertEqual(db.db.execute('SELECT count(*) FROM outages').fetchone()[0],0)

    def test_outage_journal_separate_and_idempotent(self):
        with Journal(':memory:',simulation=True) as db,patch('notify.outage') as fn:
            run=db.start('Камера',0)
            for e in ('open','open','restored','restored'):outage_event(db,run,e,7.)
            self.assertEqual(fn.call_count,2)
            self.assertFalse(db.entries())
            self.assertEqual(tuple(db.db.execute("SELECT resolution,duration_s FROM outages").fetchone()),('restored',7.))


if __name__=='__main__':unittest.main()



