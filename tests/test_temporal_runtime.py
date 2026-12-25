"""Проверки причинности, границ ролей и независимости от имени файла."""
import json
import sys
import unittest
import shutil
import tempfile
from pathlib import Path
import numpy as np
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(ROOT/'src'))
from observation_states import Tracker
from temporal_features import COLUMNS,geometry,labels,windows
from temporal_runtime import StreamFeatures,read_weights,predict,eligible
from skeleton import render
from test_motion import skel
from pipeline import process,policy
from research.holdout import statistics,result


class TemporalTests(unittest.TestCase):
    def test_horizontal_from_start(self):
        d=Tracker()
        obs=[d.step(t,skel(1)) for t in range(0,3200,100)]
        self.assertEqual(obs[0].phase,'low')
        self.assertEqual(obs[20].phase,'prolonged')
        self.assertFalse(any(x.event for x in obs))

    def test_missing_is_unknown_then_absent(self):
        tr=Tracker()
        z=np.zeros((33,3))
        self.assertEqual(tr.step(0,z).phase,'unknown')
        self.assertEqual(tr.step(100,skel(0)).phase,'normal')
        self.assertEqual(tr.step(400,z).phase,'unknown')
        self.assertEqual(tr.step(800,z).phase,'outside')
        self.assertFalse(tr.active)

    def test_low_does_not_span_gap(self):
        tr=Tracker()
        for t in range(0,2000,100):tr.step(t,skel(1))
        tr.step(2000,np.zeros((33,3)))
        self.assertEqual(tr.step(2100,skel(1)).phase,'low')

    def test_fall_in_progress_no_vertical(self):
        tr=Tracker()
        a=tr.step(0,skel(.76))
        b=tr.step(160,skel(.95),external=True)
        self.assertIsNone(a.event)
        self.assertEqual((b.event,b.incident,b.signal_method),('alert',1,'temporal'))
        self.assertIsNone(b.vector)
        self.assertTrue(tr.active)
        self.assertIsNone(tr.step(320,skel(1),external=True).event)

    def test_outage_no_recovery(self):
        tr=Tracker()
        tr.step(0,skel(0))
        tr.step(200,skel(.7),external=True)
        r=tr.step(1100,np.zeros((33,3)),external=True)
        self.assertEqual((r.phase,r.event,tr.active),('outside',None,True))

    def test_no_painting_unreliable(self):
        tr=Tracker()
        a=skel(0)
        obs=tr.step(0,a)
        raw={i:tuple(pt) for i,pt in enumerate(a) if pt[2]}
        raw[15]=(12,18,.02)
        frame=np.full((480,640,3),111,dtype=np.uint8)
        render(obs,frame,raw,False)
        self.assertTrue((obs.original==111).all())
        self.assertTrue((obs.skeleton[18,12]==[37,23,11]).all())

    def test_right_causality(self):
        t=np.arange(34)*125
        a=np.stack([skel(min(i/25,1.)) for i in range(len(t))])
        x,ok,_=geometry(t,a)
        for width in (750,1500):
            w,usable=windows(t,x,ok,width)
            b=a.copy()
            b[20:]=0
            x2,ok2,_=geometry(t,b)
            w2,usable2=windows(t,x2,ok2,width)
            np.testing.assert_array_equal(w[:20],w2[:20])
            np.testing.assert_array_equal(usable[:20],usable2[:20])

    def test_missing_not_interpolated(self):
        t=np.array([0,125,250,375,500,1250])
        a=np.stack([skel(.1*i) for i in range(len(t))])
        a[2]=0
        x,good,_=geometry(t,a)
        w,usable=windows(t,x,good,750)
        self.assertEqual(usable.tolist(),[False,True,False,False,True,False])
        self.assertEqual(x.shape,(6,105))
        self.assertEqual(x[2,COLUMNS.index('j11_visible')],0)
        self.assertFalse(w[-1,:-1].any())

    def test_labels(self):
        labels_ms=labels(np.array([0,101,300,450,700,888,1000,1200,1350]),
                         [(0,0,120),(1,120,400),(2,400,700),(5,700,800),(7,800,1000),
                          (9,1000,1150),(10,1150,1250)])
        self.assertEqual(labels_ms.tolist(),[0,0,1,2,4,5,-1,6,-1])

    def test_no_static_energy(self):
        t=np.arange(20)*125
        x,good,_=geometry(t,np.stack([skel(1)]*len(t)))
        w,use=windows(t,x,good,750)
        self.assertTrue(use.any())
        self.assertFalse(eligible(w).any())

    def test_normalization(self):
        t=np.array([0,120,280,530])
        a=np.stack([skel(k) for k in (.0,.2,.4,.7)])
        b=a.copy()
        b[:,:,:2]=b[:,:,:2]*2.1+34.
        x,_,_=geometry(t,a)
        y,_,_=geometry(t,b)
        np.testing.assert_allclose(x,y,atol=.002)

    def test_live_and_window_agree(self):
        cfg=policy()
        m=read_weights(ROOT/'models'/cfg['weights'])
        live=StreamFeatures(m)
        t=np.arange(40)*125
        p=np.stack([skel(abs(np.sin(i/15))) for i in range(len(t))])
        p[7:18]=0
        x,good,_=geometry(t,p)
        w,use=windows(t,x,good,int(m['window_ms']))
        y=predict(m,w)*(eligible(w)&use)
        observed=np.array([live.step(ms,a)[0] for ms,a in zip(t,p)])
        np.testing.assert_allclose(observed,y,atol=.0002)

    def test_unknown_and_false_alarm_timing(self):
        r=dict(sequence='случай',truth=1,fall_start_ms=1000,fall_end_ms=1300)
        rec=result(r,[400,600],20,22)
        out=statistics([rec])
        self.assertEqual((out['TP'],out['event_tp'],out['event_fp'],out['event_fn']),(1,0,2,1))
        self.assertEqual(result(r,[],0,44)['status'],'недостаточно наблюдений')

