"""Единое представление точек для MediaPipe и экспериментального YOLO11n Pose."""
from pathlib import Path
import cv2
import numpy as np
from model import ROOT, MODEL, checked

NAMES={'lite':MODEL, 'full':ROOT/'models/pose_landmarker_full.task',
       'heavy':ROOT/'models/pose_landmarker_heavy.task','yolo':ROOT/'models/yolo11n-pose.onnx'}
CORE=(11,12,23,24)


class Engine:
    """Изображение BGR -> словарь индекса, координат в пикселях и качества точки."""
    def __init__(self,path=MODEL):
        self.path=Path(path)
        self.last=None
        self.net=None
        self.yolo=self.path.suffix=='.onnx'

    def __enter__(self):
        if self.yolo:
            import onnxruntime as rt
            opt=rt.SessionOptions()
            opt.intra_op_num_threads=2
            opt.inter_op_num_threads=1
            self.net=rt.InferenceSession(checked(self.path),opt,providers=['CPUExecutionProvider'])
        else:
            import mediapipe as mp
            self.mp=mp
            vis=mp.tasks.vision
            options=vis.PoseLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_buffer=checked(self.path)),
                running_mode=vis.RunningMode.VIDEO,num_poses=1,
                min_pose_detection_confidence=.4,min_pose_presence_confidence=.4,min_tracking_confidence=.5)
            self.net=vis.PoseLandmarker.create_from_options(options)
        self.last=None
        return self

    def close(self):
        if self.net is not None and not self.yolo:
            self.net.close()
        self.net=None

    def __exit__(self,*args):
        self.close()

    def __call__(self,frame,ms):
        if self.last is not None:
            if ms<=self.last:
                raise ValueError('Нарушена последовательность меток времени.')
            if ms-self.last>600 and not self.yolo:
                self.close()
                self.__enter__()
        self.last=ms
        h,w=frame.shape[:2]
        if self.yolo:
            scale=min(640/w,480/h)
            ww,hh=round(w*scale),round(h*scale)
            x,y=(640-ww)//2,(480-hh)//2
            padded=np.full((480,640,3),114,dtype=np.uint8)
            padded[y:y+hh,x:x+ww]=cv2.resize(frame,(ww,hh))
            blob=cv2.dnn.blobFromImage(padded,1/255,swapRB=True)
            out=self.net.run(None,{'images':blob})[0][0]
            person=out[:,int(np.argmax(out[4]))]
            if person[4]<.4:
                return {}
            ids=[0,2,5,7,8,11,12,13,14,15,16,23,24,25,26,27,28]
            return {k:(float((a-x)/scale),float((b-y)/scale),float(q))
                    for k,(a,b,q) in zip(ids,person[5:].reshape(-1,3))
                    if x<=a<x+ww and y<=b<y+hh}
        image=self.mp.Image(image_format=self.mp.ImageFormat.SRGB,data=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB))
        poses=self.net.detect_for_video(image,int(ms)).pose_landmarks
        return {k:(pt.x*w,pt.y*h,min(pt.visibility,pt.presence))
                for k,pt in enumerate(poses[0]) if 0<=pt.x<=1 and 0<=pt.y<=1} if poses else {}


def packet(points):
    out=np.zeros((33,3),np.float32)
    for k,item in points.items():
        out[k]=item
    return out
