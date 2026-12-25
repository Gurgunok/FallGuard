"""Синтетические проверки геометрии, ограничений времени и протокола оценки."""
from pathlib import Path
import math
import sys
import unittest
from unittest.mock import patch
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from motion import DetectorV2,Motion,measure
from pipeline import demo,process
from research.verify_study import match


def skel(k):
    # Плавный поворот корпуса с движением таза вниз на 1,4 длины торса.
    a=k*math.pi/2
    pts=np.zeros((33,3),float)
    for i,x,y in [(0,0,-140),(11,-25,-100),(12,25,-100),(23,-22,0),(24,22,0),
                  (25,-14,65),(26,14,65),(27,-14,140),(28,14,140)]:
        pts[i]=[260+x*math.cos(a)-y*math.sin(a),200+140*k+x*math.sin(a)+y*math.cos(a),.95]
    return pts


def samples(duration=600):
    return [(t,skel(max(0,min(1,(t-300)/duration)))) for t in range(0,duration+2001,100)]


def run(rows):
    d=DetectorV2()
    return [d.step(t,x) for t,x in rows]


class Movement(unittest.TestCase):
    def test_slow_fast(self):
        for span in (400,1500):
            events=[r for r in run(samples(span)) if r.event]
            self.assertEqual([r.event for r in events],['alert','inactive'])
            self.assertLess(events[0].ms,300+span+100)
            self.assertEqual(events[0].incident,events[1].incident)
    def test_prefix(self):
        before=run(samples()[:10])
        after=run(samples())
        self.assertEqual([(r.ms,r.event,r.angle) for r in before],
                         [(r.ms,r.event,r.angle) for r in after[:len(before)]])
    def test_unreliable(self):
        a=skel(0)
        a[24,2]=.1
        self.assertIsNone(measure(5,a))
        a[24,2]=.35
        self.assertIsNotNone(measure(5,a))
        a[11,0]=float('nan')
        self.assertIsNone(measure(6,a))
    def test_bounded_bridge(self):
        m=Motion()
        m.step(0,skel(0))
        self.assertIsNone(m.step(100,np.zeros((33,3)))[0])
        m.step(200,skel(.1))
        self.assertTrue(any(r.filled and r.t==100 for r in m.history))
        m.step(300,np.zeros((33,3)))
        self.assertIsNone(m.step(490,skel(.8))[1])
        self.assertEqual(len(m.history),1)
    def test_no_interpolation_at_jump(self):
        m=Motion()
        m.step(10,skel(0))
        m.step(90,np.zeros((33,3)))
        self.assertIsNone(m.step(200,skel(1))[1])
    def test_dropout_open(self):
        d=DetectorV2()
        for t,a in samples()[:11]:
            d.step(t,a)
        self.assertTrue(d.active)
        out=d.step(8000,np.zeros((33,3)))
        self.assertEqual((out.event,out.state,d.active),(None,'Поза неизвестна',True))
        self.assertIsNone(d.step(8200,skel(1)).event)
    def test_rearm(self):
        rows=samples()+[(t,skel(0)) for t in range(2700,3700,100)]+[(3700+t,x) for t,x in samples()]
        self.assertEqual([(r.event,r.incident) for r in run(rows) if r.event],
                         [('alert',1),('inactive',1),('recovered',1),('alert',2),('inactive',2)])
    def test_idle(self):
        self.assertFalse(any(r.event for r in run([(t,skel(1)) for t in range(0,4000,100)])))
    def test_frame_sampling_and_privacy(self):
        image=np.full((480,640,3),133,np.uint8)
        with patch('pipeline.Engine') as net:
            net.return_value.__enter__.return_value.return_value={}
            a=list(process((i,t,image) for i,t in enumerate((0,35,60,65,123))))
        self.assertEqual([r.ms for r in a],[0,60,123])
        self.assertEqual(a[-1].quality,0)
        self.assertFalse(np.any(a[-1].skeleton==133))
        self.assertFalse(np.shares_memory(a[-1].original,a[-1].skeleton))
    def test_window_matching(self):
        self.assertEqual(match([49,50,53,60],50,60),(1,3,0))
        self.assertEqual(match([60],50,60),(0,1,None))
        self.assertEqual(match([400],None,None),(None,1,None))
    def test_demo_times(self):
        self.assertEqual([(r.event,r.ms) for r in demo() if r.event],
                         [('alert',2025),('inactive',3450),('recovered',6150)])

