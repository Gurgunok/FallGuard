"""Общий путь обработки для интерфейса, командной строки и эксперимента."""
import math
import cv2
import numpy as np
from detector import Detector, Pose
from media import video
from model import MODEL, checked

LINKS = [(11,12),(11,23),(12,24),(23,24),(11,13),(13,15),(12,14),
         (14,16),(23,25),(25,27),(24,26),(26,28)]
CORE = (11, 12, 23, 24)


def extract(points):
    if any(i not in points for i in CORE):
        return None
    def center(i):
        return tuple((a+b)/2 for a,b in zip(points[i],points[i+1]))
    xs, ys = zip(*(points[i] for i in (*CORE,25,26,27,28,0) if i in points))
    p = Pose(*center(11), *center(23), (max(xs)-min(xs))/max(1,max(ys)-min(ys)))
    return p if p.length >= 12 else None


def draw(frame, points, active):
    color = (69,86,252) if active else (169,224,40)
    for i, j in LINKS:
        if i in points and j in points:
            cv2.line(frame,points[i],points[j],(42,36,23),5,cv2.LINE_AA)
            cv2.line(frame,points[i],points[j],color,3,cv2.LINE_AA)
    for i, point in points.items():
        if i in CORE:
            cv2.circle(frame, point, 5, (255,255,255), -1, cv2.LINE_AA)
    return frame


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
