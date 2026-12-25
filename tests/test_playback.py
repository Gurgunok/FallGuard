"""Изолированные тесты проигрывателя, границ времени и пакетной обработки."""
import csv
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import threading
import unittest

import av
import cv2
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from batch import analyze_folder, export_csv
from playback import Playback, Cancelled, media_id


def source(path, fps=25, n=18):
    """Технические цветовые кадры без съёмки и без загруженных весов."""
    out=cv2.VideoWriter(str(path),cv2.VideoWriter_fourcc(*"mp4v"),fps,(240,160))
    if not out.isOpened():
        raise RuntimeError("Нужен кодек mp4v")
    try:
        for i in range(n):
            out.write(np.full((160,240,3),(10+i,20,180),np.uint8))
    finally:
        out.release()


def render(item,frame,raw,active):
    item.original=frame
    item.skeleton=np.full_like(frame,35 if active else 22)
    item.frame=frame.copy()
    return item


def instrument(frames):
    """Контрольная функция имеет явную память по всем прошлым моментам."""
    previous=None
    cumulative=0
    for i,t,frame in frames:
        if previous is not None and t-previous<60:
            continue
        cumulative+=t
        previous=t
        event={160:"alert",320:"inactive",480:"recovered"}.get(t)
        item=SimpleNamespace(index=i,ms=t,state="Измерено",posture="Измерено",quality=.75,
                             pose=object(),points={},features={"hip_drop":cumulative},event=event,
                             incident=int(t>=160),angle=30.,speed=None,drop=None)
        yield render(item,frame,{},160<=t<480)


def no_pose(frames):
    for item in instrument(frames):
        item.pose=item.event=None
        yield item


class PlaybackTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.path=self.folder/"пример.mp4"
        source(self.path)

    def player(self,**kwargs):
        return Playback(self.path,analyzer=instrument,renderer=render,**kwargs)

    def test_no_lookahead_and_source_frame_step(self):
        with self.player() as p:
            self.assertEqual(p.seek(139).ms,80)
            self.assertEqual(p.markers,[])
            self.assertEqual(p.pop_events(),[])
            raw=p.step(+1)
            self.assertEqual((raw.index,raw.ms,raw.measured),(4,120,False))
            self.assertIsNone(raw.pose)
            self.assertEqual(p.next_frame().event,"alert")
            self.assertEqual([e.ms for e in p.pop_events()],[160])
            self.assertEqual(p.markers,[160])
            self.assertEqual(p.step(-1).ms,120)
            self.assertEqual(p.next_frame().event,"alert")
            self.assertEqual(p.pop_events(),[])

    def test_rebuild_after_eviction_and_eof(self):
        with self.player(cache_size=2) as p:
            reference=[]
            while (r:=p.next_frame()) is not None:
                reference.append((r.ms,r.features["hip_drop"],r.event))
            self.assertEqual((p.duration_ms,p.total_frames),(680,18))
            self.assertEqual(len(p._memo),2)
            self.assertEqual(len(p.pop_events()),3)
            self.assertEqual(p.step(1).ms,680)
            self.assertIsNone(p.next_frame())
            r=p.restart()
            repeat=[]
            while r is not None:
                repeat.append((r.ms,r.features["hip_drop"],r.event))
                r=p.next_frame()
            self.assertEqual(repeat,reference)
            self.assertEqual(p.pop_events(),[])
            self.assertEqual(p.measured,len(reference))
            self.assertEqual(p.known,p.measured)
            self.assertTrue(all(item.original is None for item,_ in p._memo.values()))

    def test_jump_crosses_markers(self):
        with self.player() as p:
            self.assertEqual(p.seek(515).ms,480)
            self.assertEqual([x.event for x in p.pop_events()],["alert","inactive","recovered"])
            self.assertEqual(p.seek(160).ms,160)
            self.assertEqual(p.pop_events(),[])
            self.assertLess(float(p.seek(160).skeleton.mean()),36.)
            self.assertEqual(p.seek(-1).ms,0)
            self.assertEqual(p.seek(99999).ms,640)

    def test_export_preserves_time_and_playhead(self):
        with self.player() as p:
            p.seek(80)
            output=self.folder/"приватно.mp4"
            table=self.folder/"измерения.csv"
            self.assertEqual(p.export_video(output,mode="privacy"),9)
            self.assertEqual(p.export_csv(table),9)
            self.assertEqual(p.ms,80)
            self.assertEqual(p.markers,[])
            self.assertEqual(p.pop_events(),[])
            with av.open(str(output)) as src:
                self.assertFalse(src.streams.audio)
                items=list(src.decode(video=0))
                self.assertEqual([round(x.time*1000) for x in items],list(range(0,641,80)))
                self.assertLess(items[0].to_ndarray(format="bgr24")[:120].mean(),35)
            with table.open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f,delimiter=";"))
            self.assertEqual(rows[2]["Событие"],"alert")
            self.assertEqual(float(rows[2]["hip_drop"]),240)
            with self.assertRaises(ValueError):
                p.export_video(self.path)

    def test_cancel_keeps_existing(self):
        stop=threading.Event()
        output=self.folder/"метрики.csv"
        output.write_text("исходный файл",encoding="utf-8")
        with self.player() as p:
            stop.set()
            with self.assertRaises(Cancelled):
                p.export_csv(output,stop)
            self.assertEqual(output.read_text(encoding="utf-8"),"исходный файл")
            self.assertEqual(list(self.folder.glob(".fallguard-*")),[])
        self.assertEqual(analyze_folder(self.folder,stop=stop,analyzer=instrument),[])

    def test_variable_frame_rate(self):
        for fps in (10,24,30,50):
            path=self.folder/f"тест_{fps}.mp4"
            source(path,fps,16)
            with Playback(path,analyzer=instrument,renderer=render) as p:
                p.seek(100000)
                self.assertLessEqual(abs(p.duration_ms-round(15000/fps)),1)
                self.assertTrue(all(y-x>=60 for x,y in zip(p._sample_ms,p._sample_ms[1:])))

    def test_irregular_pts_and_explicit_export(self):
        """Переменный шаг PTS, автономная навигация и отсутствие влияния соседнего CSV."""
        path=self.folder/"неровная шкала.mp4"
        pts=[0,39,80,170,219,251,313,400,503,540]
        with av.open(str(path),"w") as out:
            stream=out.add_stream("libx264",rate=20)
            stream.codec_context.width=240
            stream.codec_context.height=160
            stream.codec_context.thread_count=1
            stream.codec_context.time_base=stream.time_base=Fraction(1,1000)
            for i,t in enumerate(pts):
                frame=av.VideoFrame.from_ndarray(np.full((160,240,3),i*20,np.uint8),format="bgr24")
                frame.pts=5000+t
                frame.time_base=Fraction(1,1000)
                for pkt in stream.encode(frame):
                    out.mux(pkt)
            for pkt in stream.encode(None):
                out.mux(pkt)
        path.with_suffix(".csv").write_text("1,0\n2,0\n",encoding="utf-8")
        with Playback(path,analyzer=instrument,renderer=render) as p:
            self.assertEqual(p.seek(10000).ms,503)
            self.assertEqual(list(p._times),pts)
            r=p.seek(250)
            self.assertEqual(r.ms,170)
            self.assertAlmostEqual(r.original.mean(),60,delta=6)
            self.assertEqual(p.step(1).ms,219)
            self.assertAlmostEqual(p.step(-2).original.mean(),40,delta=6)
            out=self.folder/"экспорт.mp4"
            self.assertEqual(p.export_video(out,mode="overlay"),7)
            with av.open(str(out)) as clip:
                self.assertEqual([round(x.time*1000) for x in clip.decode(video=0)],
                                 [0,80,170,251,313,400,503])

    def test_batch_unknown_rename_and_error(self):
        renamed=self.folder/"=другое.mp4"
        renamed.write_bytes(self.path.read_bytes())
        self.assertEqual(media_id(renamed),media_id(self.path))
        (self.folder/"повреждение.mp4").write_bytes(b"bad")
        (self.folder/"не видео.txt").write_text("...")
        progress=[]
        rows=analyze_folder(self.folder,analyzer=instrument,on_row=progress.append)
        self.assertEqual(progress,rows)
        good=[row for row in rows if not row["error"]]
        self.assertEqual(len(good),2)
        keys=["duration_ms","detected","first_ms","incidents","pose_ratio"]
        self.assertEqual([[r[k] for k in keys] for r in good],[[680,True,160,1,1.]]*2)
        self.assertEqual(sum(r["detected"] is None for r in rows),1)
        output=self.folder/"пакет.csv"
        self.assertEqual(export_csv(output,rows),3)
        self.assertIn("'=другое.mp4",output.read_text(encoding="utf-8-sig"))
        rows=analyze_folder(self.folder,analyzer=no_pose)
        self.assertTrue(all(r["detected"] is None for r in rows))


if __name__=="__main__":
    unittest.main()
