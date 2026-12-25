"""Эталонный детектор с MediaPipe Lite для исходного эксперимента."""
import math
import cv2
import numpy as np
from detector import Detector
from media import video
from model import MODEL, checked

from pose_geometry import draw, extract


def process(frames, model=MODEL):
    import mediapipe as mp
    vision = mp.tasks.vision
    opts = vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_buffer=checked(model)),
        running_mode=vision.RunningMode.VIDEO,
        num_poses=1, min_pose_detection_confidence=0.4,
        min_pose_presence_confidence=0.4, min_tracking_confidence=0.5)
    d = Detector()
    with vision.PoseLandmarker.create_from_options(opts) as net:
        for i, ms, frame in frames:
            h, w = frame.shape[:2]
            image = mp.Image(image_format=mp.ImageFormat.SRGB,
                             data=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB))
            poses = net.detect_for_video(image, ms).pose_landmarks
            points = {k:(round(pt.x*w),round(pt.y*h)) for k,pt in enumerate(poses[0])
                      if min(pt.visibility,pt.presence) >= 0.45
                      and 0 <= pt.x <= 1 and 0 <= pt.y <= 1} if poses else {}
            r = d.step(ms, extract(points))
            r.frame = draw(frame, points, d.active) if r.pose else frame
            yield r


def analyze(path, model=MODEL):
    yield from process(video(path), model)


def demo():
    """Детерминированное движение без нейросети и без использования съёмки."""
    d = Detector()
    for t in range(0, 7501, 50):
        a = min(1., max(0.,(t-1600)/650), max(0.,(6000-t)/1400))*math.pi/2
        hx, hy = 264+round(105*math.sin(a)), 248+round(140*(1-math.cos(a)))
        def loc(x,y):
            return (hx+round(x*math.cos(a)-y*math.sin(a)),
                    hy+round(x*math.sin(a)+y*math.cos(a)))
        points = {0:loc(0,-153)}
        for j,s in enumerate((-1,1)):
            for idx,x,y in [(11,34,-108),(13,48,-53),(15,52,5),
                            (23,22,0),(25,22,74),(27,25,152)]:
                points[idx+j] = loc(s*x,y)
        frame = np.full((480,640,3), (53,37,22), np.uint8)
        cv2.line(frame,(54,445),(586,445),(107,92,80),2)
        cv2.circle(frame,points[0],26,(232,241,245),-1,cv2.LINE_AA)
        r = d.step(t, extract(points))
        r.frame = draw(frame,points,d.active)
        yield r
