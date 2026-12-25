"""Испытания на заданных координатах. Здесь нет результатов работы нейросети."""
import math
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from detector import Detector, Pose
from pipeline import extract, demo
from media import video, times
from research.evaluate import stats, partition


def pose(y=200, angle=0, w=0.35):
    a=math.radians(angle)
    return Pose(250+100*math.sin(a),y-100*math.cos(a),250,y,w)


def run(poses):
    d = Detector()
    return [d.step(t,p) for t,p in poses]


def events(items):
    return [(x.ms, x.event, x.incident) for x in items if x.event]


U, L = pose(), pose(305,80,2.1)
FALL = [(0,U),(185,U),(337,pose(226,23)),(503,L)]
QUIET = [(t,L) for t in range(603,2904,100)]
RISE = [(t,U) for t in range(613,1214,100)]


class Logic(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(events(run([(t,pose(200+15*math.sin(t))) for t in range(0,2000,53)])),[])

    def test_bend(self):
        self.assertEqual(events(run([(0,U),(200,pose(205,35)),(400,pose(215,75,1.3)),(600,U)])),[])

    def test_sitting(self):
        self.assertEqual(events(run([(0,U),(190,pose(230,4)),(350,pose(274,10,0.6))])),[])

    def test_fast_recovery(self):
        self.assertEqual(events(run(FALL+RISE)),[(503,'alert',1),(1113,'recovered',1)])

    def test_immediate(self):
        self.assertEqual(events(run(FALL)),[(503,'alert',1)])

    def test_inactive_no_duplicate(self):
        self.assertEqual(events(run(FALL+QUIET)),[(503,'alert',1),(1703,'inactive',1)])

    def test_motion_after_inactivity(self):
        r = run(FALL+QUIET+[(3003,pose(330,65,1.3))])
        self.assertEqual(r[-1].state,'Низкая поза')
        self.assertEqual(len(events(r)),2)

    def test_frontal(self):
        p = Pose(262, 250, 250, 306, 1.25)
        self.assertEqual(events(run([(0,U),(185,U),(337,pose(226,8)),(503,p)])),
                         [(503,'alert',1)])

    def test_second(self):
        self.assertEqual(events(run(FALL+RISE+[(t+1300,p) for t,p in FALL])),
                         [(503,'alert',1),(1113,'recovered',1),(1803,'alert',2)])

    def test_missing(self):
        r = run(FALL+[(603,None),(703,None),(803,L)])
        self.assertEqual(r[-2].state,'Поза неизвестна')
        self.assertEqual(events(r),[(503,'alert',1)])
        self.assertIsNone(extract({11:(1,1),12:(3,4),23:(3,8)}))
        self.assertEqual(events(run([(0,U),(100,None),(240,L)])),[])

    def test_clock(self):
        self.assertEqual(events(run([(0,U),(800,L)])),[])
        with self.assertRaises(ValueError):
            run([(0,U),(0,L)])

    def test_long_gap(self):
        self.assertEqual(events(run(FALL+[(2500,L)])),[(503,'alert',1)])

    def test_demo(self):
        self.assertEqual([x.event for x in demo() if x.event],['alert','inactive','recovered'])

    def test_corrupt(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            f = Path(folder)/'bad.mp4'
            f.write_bytes(b'broken')
            with self.assertRaises(ValueError):
                list(video(f))
            f.with_suffix('.csv').write_text('1,0\n2,0\n',encoding='utf8')
            with self.assertRaises(ValueError):
                times(f.with_suffix('.csv'))

    def test_partition(self):
        p = list(partition())
        self.assertEqual(len(set(n for n, s in p)),70)
        self.assertEqual(sum(s=='test' for n,s in p),50)
        self.assertTrue(all((int(n.split('-')[1])<=10)==(s=='dev') for n,s in p))

    def test_rates(self):
        result = stats([dict(sequence='a',outcome=o,frames=90,seconds=3,unknown=0,alarms=0)
                        for o in ['TP','TP','FP','FN','TN']])
        self.assertEqual((result['accuracy'],result['recall'],result['f1'],result['fps']),
                         (.6,.666667,.666667,30))
