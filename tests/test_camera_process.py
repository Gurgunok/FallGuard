"""Испытание того же дочернего процесса Windows без захвата с устройства."""
from pathlib import Path
import sys
import threading
import time
import unittest
import multiprocessing as mp
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from camera import frames


class Virtual:
    def __init__(self,index,backend):
        self.counter=0
        self.mode=index
    def isOpened(self):
        return True
    def read(self):
        time.sleep(20 if self.mode==8 else .025)
        self.counter+=1
        return True,np.full((480,640,3),self.counter%255,np.uint8)
    def release(self):
        pass


class ProcessTest(unittest.TestCase):
    def test_isolated_stream(self):
        before={p.pid for p in mp.active_children()}
        stop=threading.Event()
        source=frames(7,stop,factory=Virtual,isolated=True)
        a=next(source)
        time.sleep(.16)
        b=next(source)
        self.assertGreater(b[1],a[1])
        self.assertGreater(int(b[2][0,0,0]),int(a[2][0,0,0])+1)
        self.assertEqual(b[2].shape,(480,640,3))
        stop.set()
        source.close()
        self.assertTrue({p.pid for p in mp.active_children()}<=before)

    def test_stalled_reader_cleanup(self):
        before={p.pid for p in mp.active_children()}
        with self.assertRaises(RuntimeError):
            next(frames(8,threading.Event(),factory=Virtual,isolated=True,timeout=1.6))
        self.assertTrue({p.pid for p in mp.active_children()}<=before)
