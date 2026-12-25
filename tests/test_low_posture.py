"""Испытания времени низкой позы. Только искусственные координаты и локальные потоки."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from test_motion import skel,samples
from continuity import Observations
from posture import LowEpisodes,Warning
from geometry_guard import reliable
from playback import Playback
from pipeline import process
from skeleton import render

class LowPostureTests(unittest.TestCase):
    def test_exact_default_without_fall(self):
        d=Observations()
        out=[d.step(t,skel(1)) for t in [*range(0,30000,100),29999,30000,30001,30100]]
        self.assertEqual([(r.ms,r.event) for r in out if r.event],[(30000,'low')])
        self.assertEqual((out[19].phase,out[20].phase),('low','prolonged'))
        self.assertEqual(out[-3].low_ms,30000)
        self.assertFalse(d.active)
        self.assertTrue(out[-1].risk_pending)

    def test_demo_only(self):
        for v in (0,-1,5,9,301,30.5,True):
            with self.assertRaises(ValueError):LowEpisodes(dict(seconds=v))
        for opts,ts in [(dict(seconds=12),12000),(dict(demo=True),5000)]:
            d=Observations(low_options=opts)
            self.assertEqual([r.ms for r in (d.step(t,skel(1)) for t in range(0,13000,100)) if r.event],[ts])

    def test_sofa_knees_bent_arms(self):
        for a in (skel(.14),skel(.30),skel(.0)):
            a[[25,26],0]+=68
            a[[27,28],1]-=80
            d=Observations(low_options=dict(demo=True))
            self.assertFalse(any(d.step(t,a).event for t in range(0,12000,100)))

    def test_intentional_lying_is_ambiguous(self):
        d=Observations(low_options=dict(demo=True))
        events=[r for r in (d.step(t,skel(1)) for t in range(0,13000,100)) if r.event]
        self.assertEqual([r.event for r in events],['low'])
        self.assertNotIn('падение',events[0].state)

    def test_short_gap_and_noise(self):
        d=Observations(low_options=dict(demo=True))
        out=[]
        for t in range(0,6001,100):
            a=skel(1)
            if t==2300:a[12,2]=.04
            if t==3300:a=skel(.42)
            out.append(d.step(t,a))
        events=[r for r in out if r.event]
        self.assertEqual(len(events),1)
        self.assertGreaterEqual(events[0].ms,5200)
        self.assertEqual(events[0].low_ms,5000)
        self.assertEqual(out[23].low_ms,out[22].low_ms)

    def test_long_loss_before_after_alarm(self):
        d=Observations(low_options=dict(demo=True))
        events=[]
        for t in range(0,19500,100):
            a=np.zeros((33,3)) if 4000<=t<5300 or 12000<=t<13400 else skel(1)
            r=d.step(t,a)
            if r.event:events.append((t,r.event))
        self.assertEqual(events,[(10500,'low')])
        self.assertTrue(r.risk_pending)

    def test_identity_change_and_missing_core(self):
        d=Observations(low_options=dict(demo=True))
        out=[]
        for t in range(0,12000,100):
            a=skel(1)
            if t>=4000:a[:,0]+=300
            out.append(d.step(t,a,other=a))
        self.assertEqual([r.ms for r in out if r.event],[9200])
        self.assertFalse(out[40].trusted)
        self.assertTrue(out[42].identity_changed)

    def test_recovery_and_new_unreviewed(self):
        d=Observations(low_options=dict(demo=True))
        seq=[(t,skel(1)) for t in range(0,5500,100)]
        seq+=[(t,skel(max(0,(6200-t)/800))) for t in range(5500,7100,100)]
        seq+=[(t,skel(min(1,(t-7000)/6000))) for t in range(7100,19400,100)]
        items=[d.step(t,a) for t,a in seq]
        self.assertEqual([r.event for r in items if r.event],['low','recovered','low'])
        self.assertNotEqual(items[50].incident,items[-1].incident)

    def test_immediate_fall_then_update_existing(self):
        d=Observations(low_options=dict(demo=True))
        seq=samples(400)+[(t,skel(1)) for t in range(2500,9100,100)]
        e=[r for r in (d.step(t,a) for t,a in seq) if r.event]
        self.assertEqual([r.event for r in e],['alert','inactive','low'])
        self.assertEqual(len({r.incident for r in e}),1)
        self.assertLessEqual(e[0].ms,700)

    def test_escalate_after_low(self):
        d=Observations(low_options=dict(demo=True))
        for t in range(0,5200,100):
            r=d.step(t,skel(1))
        key=r.incident
        for t in range(5200,5700,100):
            a=skel(1)
            a[:,1]+=(t-5200)*.20
            r=d.step(t,a,extra=True,eligible=True,score=.99)
            if r.event:break
        self.assertEqual((r.event,r.incident),('alert',key))

    def test_rejected_frame_no_velocity_or_timer(self):
        a=skel(0)
        a[11,:2]=[120,202]
        a[12,:2]=[400,228]
        a[23,:2]=[150,197]
        a[24,:2]=[370,203]
        d=Observations()
        r=d.step(0,a,extra=True)
        self.assertIsNone(r.pose)
        self.assertEqual(r.posture,'Недостаточно данных')
        self.assertIsNone(r.event)
        self.assertEqual(r.low_ms,0)
        self.assertIsNone(d.step(100,skel(.85)).speed)

    def test_hide_limb_with_missing_parent(self):
        a=skel(0)
        a[13]=[150,150,.05]
        a[15]=[222,110,.90]
        b,_,missing=reliable(a)
        self.assertEqual(b[15,2],0)
        self.assertIn(15,missing)
        self.assertTrue(Observations().step(0,a).trusted)

    def test_warning_only_rearms_after_reliable_exit(self):
        w=Warning()
        for t in range(0,1600,100):
            r=SimpleNamespace(identity_changed=False,ms=t,pose=object(),quality=.95,
              angle=41 if t<500 else 12,phase='warning' if t==0 else 'normal',
              event=None,features={},fall_pending=False,tracking='нет позы')
            if t==800:r.pose=None;r.phase='unknown'
            w.apply(r)
            if t==800:self.assertEqual(r.phase,'unknown')
            else:self.assertEqual(r.phase,'warning' if t<1400 else 'normal')

    def test_pause_seek_stop_restart_no_duplicates(self):
        x=skel(1)
        raw={i:tuple(a) for i,a in enumerate(x) if a[2]}
        def frames(path):
            for i in range(150):yield i+1,100*i,np.zeros((8,8,3),np.uint8)
        with patch('playback._probe',return_value=(150,14900,0)),patch('media.video',frames),patch('pipeline.Engine') as eng,patch('pipeline.policy',return_value={'mode':'v2'}):
            eng.return_value.__enter__.return_value.return_value=raw
            with Playback(__file__,low_options={'demo':True}) as p:
                for _ in range(40):p.next_frame()
                self.assertEqual(p.seek(7000).low_ms,0)
                self.assertEqual(p.pop_events(),[])
                for _ in range(50):last=p.next_frame()
                self.assertEqual((last.ms,last.low_ms),(12000,5000))
                self.assertEqual([e.event for e in p.pop_events()],['low'])
                p.restart()
                while p.next_frame() is not None:pass
                self.assertEqual(p.pop_events(),[])
            with Playback(__file__) as p:self.assertEqual(p.next_frame().low_ms,0)

if __name__=='__main__':unittest.main()

