"""Испытательный источник без физического захвата."""
from pathlib import Path
import unittest
import sys
import threading
import queue
import time
import numpy as np
import cv2
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from camera import frames, live
from detector import Detector, Pose


class Device:
    def __init__(self,ready=True):
        self.open=ready
        self.q=queue.Queue()
        self.closed=0
        self.ts=0
    def isOpened(self):
        return self.open
    def read(self):
        try:
            t=self.q.get(timeout=.35)
        except queue.Empty:
            return False,None
        if t is None:
            return False,None
        self.ts=t
        return True,np.full((24,32,3),t%255,np.uint8)
    def release(self):
        self.closed+=1
    def clock(self):
        return self.ts*1000000


class Camera(unittest.TestCase):
    def setUp(self):
        self.stop=threading.Event()
        self.dev=Device()
    def stream(self,dev):
        return frames(2,self.stop,factory=lambda *args:dev,clock=dev.clock)
    def test_denied(self):
        caps=[]
        def create(n,api):
            caps.append((n,api,Device(False)))
            return caps[-1][2]
        with self.assertRaisesRegex(RuntimeError,'недоступна'):
            next(frames(1,self.stop,factory=create))
        self.assertEqual([(i,a,c.closed) for i,a,c in caps],
                         [(1,cv2.CAP_DSHOW,1),(1,cv2.CAP_MSMF,1)])
    def test_time_and_fallback(self):
        a,b=Device(False),self.dev
        seq=frames(7,self.stop,factory=lambda i,k:a if k==cv2.CAP_DSHOW else b,clock=b.clock)
        for t in (45,81,302,1200):
            b.q.put(t)
            _,ms,x=next(seq)
            self.assertEqual((ms,x.shape),(t-45,(24,32,3)))
        self.stop.set()
        seq.close()
        self.assertEqual((a.closed,b.closed),(1,1))
    def test_read_lost_then_reconnect(self):
        for d in [self.dev,Device()]:
            seq=self.stream(d)
            d.q.put(87)
            self.assertEqual(next(seq)[1],0)
            d.q.put(None)
            with self.assertRaisesRegex(RuntimeError,'Нет кадров'):
                next(seq)
            self.assertEqual(d.closed,1)
            self.assertFalse(self.stop.is_set())
    def test_idle_without_consent(self):
        self.stop.set()
        self.assertEqual(list(frames(0,self.stop,factory=lambda *a:self.fail())),[])
        with self.assertRaises(ValueError):
            next(frames(-1,self.stop,factory=lambda *a:self.fail()))
    def test_drop_stale(self):
        d=self.dev
        seq=self.stream(d)
        d.q.put(0)
        next(seq)
        for i in range(1,21):
            d.q.put(i*30)
        deadline=time.monotonic()+1
        while d.ts!=600 and time.monotonic()<deadline:
            time.sleep(.002)
        time.sleep(.015)
        self.assertEqual(next(seq)[1],600)
        seq.close()
        self.assertEqual(d.closed,1)
    def test_one_incident_until_loss(self):
        def fake_pose(stream,model):
            det=Detector()
            for _,ms,image in stream:
                p=Pose(100,50,100,150,.3) if ms<300 else Pose(195,230,100,245,2.)
                yield det.step(ms,p)
        d=self.dev
        seq=live(0,self.stop,factory=lambda *a:d,clock=d.clock,processor=fake_pose)
        got=[]
        for t in range(0,2001,100):
            d.q.put(t)
            item=next(seq)
            if item.event:got.append((item.ms,item.incident,item.event))
        d.q.put(None)
        with self.assertRaises(RuntimeError):next(seq)
        self.assertEqual(got,[(300,1,'alert'),(1500,1,'inactive')])
        self.assertEqual(d.closed,1)

