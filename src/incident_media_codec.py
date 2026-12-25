"""Подготовка кадров и проверяемое VFR-кодирование. Здесь нет доступа к БД и сети."""
from dataclasses import dataclass
from fractions import Fraction
import math
import cv2
import numpy as np


BACKGROUND = (39, 27, 16)
LINKS = ((11,12),(11,13),(13,15),(12,14),(14,16),(11,23),(12,24),
         (23,24),(23,25),(25,27),(24,26),(26,28),(27,29),(29,31),(28,30),(30,32))
LANDMARKS = frozenset(i for pair in LINKS for i in pair)
CORE = {11,12,23,24}
TIME_BASE = Fraction(1,1000)
RAW_SIZE = (384,288)
SAFE_SIZE = (640,480)


class Cancelled(Exception):
    """Задание потеряло разрешение. Ничего не публиковать."""


def allowed(cancel):
    if cancel.is_set():
        raise Cancelled()


def _dimensions(w,h,target):
    scale = min(target[0]/w, target[1]/h)
    return max(2,2*int(w*scale/2)), max(2,2*int(h*scale/2))


@dataclass(slots=True)
class Sample:
    ms: int
    width: int
    height: int
    points: tuple
    pixels: object = None

    def clear(self):
        image, self.pixels = self.pixels, None
        if image is not None:
            image.fill(0)

    def draw(self, content):
        if content == "original":
            image = self.pixels
            if image is None:
                raise Cancelled()
            return image
        if content != "skeleton":
            raise ValueError("Недопустимый формат")
        # Белый список суставов и пустое непрозрачное поле. Никогда не используем
        # фоновое изображение, исходную миниатюру или отрисованный кадр интерфейса.
        w,h = _dimensions(self.width,self.height,SAFE_SIZE)
        out = np.empty((h,w,3), np.uint8)
        out[:] = BACKGROUND
        joints = {i: (min(w-1,round(x*w)),min(h-1,round(y*h))) for i,x,y in self.points}
        for a,b in LINKS:
            if a in joints and b in joints:
                cv2.line(out,joints[a],joints[b],(248,203,62),3,cv2.LINE_AA)
        for xy in joints.values():
            cv2.circle(out,xy,5,(248,203,62),-1,cv2.LINE_AA)
            cv2.circle(out,xy,3,(250,250,250),-1,cv2.LINE_AA)
        return out


def sample(item, *, original=False):
    """В приватном режиме от исходного кадра читаются только размеры."""
    src = getattr(item, "original", None)
    if src is None or not hasattr(src,"shape") or len(src.shape)!=3 or src.shape[2]!=3:
        return None
    h,w = src.shape[:2]
    if min(w,h)<2:
        return None
    points = {}
    trusted = (getattr(item,"pose",None) is not None
               and not getattr(item,"tracking_lost",False)
               and bool(getattr(item,"trusted",True))
               and getattr(item,"phase","") not in ("unknown","outside","lost"))
    if trusted:
        raw = getattr(item,"trusted_points",getattr(item,"points",None)) or {}
        for idx in LANDMARKS:
            if idx not in raw:
                continue
            try:
                x,y,q = map(float,raw[idx])
                if 0<=x<w and 0<=y<h and .50<=q<=1 and all(map(math.isfinite,(x,y,q))):
                    points[idx] = (idx,x/w,y/h)
            except (TypeError, ValueError, OverflowError):
                continue
    reliable = tuple(points.values()) if CORE.issubset(points) else ()
    pixels = None
    if original:
        if not isinstance(src,np.ndarray) or src.dtype != np.uint8:
            return None
        # Ограниченная копия, без ссылок на полнокадровую память источника.
        pixels = cv2.resize(src,_dimensions(w,h,RAW_SIZE),interpolation=cv2.INTER_LINEAR)
    return Sample(int(item.ms),int(w),int(h),reliable,pixels)


def jpeg(frame):
    ok, buf = cv2.imencode(".jpg",frame,[cv2.IMWRITE_JPEG_QUALITY,90])
    if not ok:
        raise ValueError("Не удалось подготовить снимок")
    return buf.tobytes()


def _encode(path, samples, content, cancel, codec):
    import av
    allowed(cancel)
    start = samples[0].ms
    w,h = _dimensions(samples[0].width,samples[0].height,RAW_SIZE if content=="original" else SAFE_SIZE)
    with av.open(str(path),mode="w",format="mp4",options={"movflags":"+faststart"}) as mux:
        video = mux.add_stream(codec,rate=15)
        context=video.codec_context
        context.width,context.height,context.pix_fmt = w,h,"yuv420p"
        video.time_base = TIME_BASE
        video.codec_context.time_base = TIME_BASE
        video.codec_context.thread_count = 1
        video.codec_context.max_b_frames = 0
        if codec=="libx264":
            context.options = {"preset":"ultrafast","tune":"zerolatency","crf":"22"}
        else:
            context.bit_rate = 800_000
        for i,s in enumerate(samples):
            allowed(cancel)
            image = s.draw(content)
            if image.shape[:2] != (h,w):
                raise ValueError("Изменился формат источника")
            frame = av.VideoFrame.from_ndarray(image, format="bgr24")
            frame.pts = s.ms-start
            frame.time_base = TIME_BASE
            frame.duration = samples[i+1].ms-s.ms if i+1<len(samples) else 1
            for packet in video.encode(frame):
                allowed(cancel)
                packet.duration = frame.duration
                mux.mux(packet)
        for packet in video.encode():
            allowed(cancel)
            mux.mux(packet)
    allowed(cancel)


def validate(path, expected, cancel):
    """Проверяется весь поток, включая PTS. Нет звука и вложенных изображений."""
    import av
    seen = []
    with av.open(str(path),options={"protocol_whitelist":"file"}) as src:
        if len(src.streams)!=1 or len(src.streams.video)!=1:
            raise ValueError("Недопустимые дорожки видео")
        src.streams.video[0].codec_context.thread_count = 1
        for f in src.decode(video=0):
            allowed(cancel)
            seen.append(round(f.pts*f.time_base*1000))
    if list(expected) != seen:
        raise ValueError("Не прошла проверка временной шкалы MP4")


def encode(path, samples, content, cancel):
    import av
    try:
        av.Codec("libx264","w")
        codec = "libx264"
    except (ValueError, av.error.FFmpegError):
        codec = "mpeg4"
    _encode(path,samples,content,cancel,codec)
    validate(path,(s.ms-samples[0].ms for s in samples),cancel)


def thumbnail(path, trigger_ms):
    import av
    with av.open(str(path),options={"protocol_whitelist":"file"}) as src:
        src.streams.video[0].codec_context.thread_count = 1
        for frame in src.decode(video=0):
            ms = round(1000*frame.pts*frame.time_base)
            if ms == trigger_ms:
                return jpeg(frame.to_ndarray(format="bgr24"))
            if ms > trigger_ms:
                break
    return None
