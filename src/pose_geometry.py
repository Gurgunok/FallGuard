"""Общие связи скелета и операции над набором координат."""
import cv2
from detector import Pose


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
