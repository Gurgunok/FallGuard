"""Локальный проигрыватель с причинным вычислением поз и перемоткой.

Экземпляр принадлежит одному рабочему потоку. На диск автоматически не пишутся
ни кадры, ни координаты. Пройденное время хранится компактно. Количество
снимков признаков для мгновенного возврата ограничено. При промахе кэша
поток заново вычисляется от начала, включая внутреннее состояние MediaPipe.
"""
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import contextmanager, closing
from copy import copy
import csv
import hashlib
import json
import math
from pathlib import Path
import tempfile
from time import perf_counter
from types import SimpleNamespace

from fractions import Fraction

import av
import cv2
import numpy as np

import media
import pipeline


class Cancelled(RuntimeError):
    def __init__(self):
        super().__init__("Обработка остановлена")


def _check(stop):
    if stop is not None and stop.is_set():
        raise Cancelled()


def media_id(path, stop=None):
    """Идентификатор записи для журнала. Этот хеш не используется детектором."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError("Не найден локальный видеофайл")
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            _check(stop)
            data = f.read(1024 * 1024)
            if not data:
                return h.hexdigest()
            h.update(data)


def _source(path):
    return av.open(str(path), options={"protocol_whitelist":"file"})


def _probe(path):
    """Начальная оценка длины шкалы. В детектор поступают только реальные PTS."""
    try:
        with _source(path) as clip:
            if not clip.streams.video:
                raise ValueError("В файле нет видеодорожки.")
            stream = clip.streams.video[0]
            stream.codec_context.thread_count = 2
            duration = (float(stream.duration*stream.time_base) if stream.duration and stream.time_base
                        else float(clip.duration or 0)/av.time_base)
            count = int(stream.frames or 0)
            first = next(clip.decode(stream),None)
            if first is None or first.pts is None or first.time_base is None:
                raise ValueError("Не удалось прочитать время первого кадра.")
            end = duration*(count-1)/count if count>0 else duration
            return count, max(0,round(end*1000)), first.pts*first.time_base
    except (OSError,av.error.FFmpegError) as ex:
        raise ValueError("Видео не удалось открыть. Проверьте формат или кодек.") from ex


def _detached(item):
    result = copy(item)
    result.frame = result.original = result.skeleton = None
    return result


@contextmanager
def _output(path, suffix, source=None):
    dest = Path(path)
    if dest.suffix.lower() != suffix:
        raise ValueError("Укажите расширение " + suffix)
    if source and dest.exists() and dest.resolve() in (Path(source).resolve(), Path(source).with_suffix(".csv").resolve()):
        raise ValueError("Выберите отдельное имя для экспорта, чтобы сохранить исходник и синхронизацию.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(dir=dest.parent, suffix=suffix, prefix=".fallguard-", delete=False)
    tmp = Path(file.name)
    file.close()
    try:
        yield tmp
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


class Playback:
    """Навигация по исходным индексам с единицы и исходным миллисекундам."""

    def __init__(self, path, stop=None, *, analyzer=None, renderer=None, cache_size=2048, low_options=None):
        self.path = Path(path)
        self.stop = stop
        from posture import LowEpisodes
        self.low=LowEpisodes(low_options)
        self._native=analyzer is None
        self._low_frontier=-1
        self._low_options=low_options
        self.analyzer = analyzer or (lambda frames:pipeline.process(frames,defer_low=True))
        self.renderer = renderer or pipeline.render
        self.media_id = media_id(self.path, stop)
        self.total_frames, self.duration_ms, self._first_pts = _probe(self.path)
        self.index = self.ms = self.known = 0
        self._cost = 0.
        self._times = array("q")
        self._samples = array("q")
        self._sample_ms = array("q")
        self._valid_counts = array("q",[0])
        self._limit = max(1, int(cache_size))
        self._memo = OrderedDict()
        self._signals = []
        self._to_emit = 0
        self._pending = []
        self._stream = self._cap = self._last = None
        self._secondary = None
        self._secondary_index = 0
        self._exhausted = self._closed = False
        self._position = 0
        self._active = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self._stream is not None:
            self._stream.close()
            self._stream = None
        if self._secondary is not None:
            self._secondary.close()
            self._secondary = None
        if self._cap is not None:
            self._cap.close()
            self._cap = None
        self._memo.clear()
        self._last = None
        self._closed = True

    @property
    def measured(self):
        return len(self._samples)

    @property
    def processed_ms(self):
        return self._sample_ms[-1] if self._sample_ms else 0

    @property
    def fps(self):
        return self.measured / self._cost if self._cost else 0.

    @property
    def markers(self):
        return [r.ms for r in self._signals[:self._to_emit] if r.event=="alert"]

    def pop_events(self):
        pending, self._pending = self._pending, []
        return pending

    def coverage(self, ms):
        """Одно наблюдение учитывается один раз, даже при повторном поиске."""
        begin=bisect_left(self._sample_ms,max(0,ms-5000))
        end=bisect_right(self._sample_ms,ms)
        return end-begin,self._valid_counts[end]-self._valid_counts[begin]

    def _alive(self):
        if self._closed:
            raise RuntimeError("Источник уже закрыт")
        _check(self.stop)

    def _frames(self):
        with closing(media.video(self.path)) as source:
            for i, t, frame in source:
                self._alive()
                if i > len(self._times):
                    if i != len(self._times)+1 or (self._times and t<=self._times[-1]):
                        raise ValueError("Нарушена последовательность исходных кадров.")
                    self._times.append(t)
                elif self._times[i-1] != t:
                    raise RuntimeError("Шкала записи изменилась во время воспроизведения.")
                yield i, t, frame

    def _iterate(self):
        with closing(self._frames()) as raw:
            yield from self.analyzer(raw)

    def _rewind(self):
        if self._stream is not None:
            self._stream.close()
        self._stream = self._iterate()
        self._position = 0
        self._active = False
        self._last = None

    def _advance(self):
        """Единственное место, где меняется причинная история текущего анализатора."""
        self._alive()
        if self._stream is None:
            self._rewind()
        started = perf_counter()
        item = next(self._stream, None)
        if item is None:
            if self._position < self.measured:
                raise RuntimeError("При повторе видео доступно меньше наблюдений.")
            self._exhausted = True
            self.total_frames = len(self._times)
            self.duration_ms = self._times[-1] if self._times else 0
            return False
        self._alive()
        i = item.index
        if not (1 <= i <= len(self._times) and item.ms == self._times[i-1]):
            raise RuntimeError("Результат анализа не совпал с временной меткой кадра.")
        if self._position == self.measured:
            if self.measured and i <= self._samples[-1]:
                raise ValueError("Повтор измерения без перезапуска анализатора.")
            self._samples.append(i)
            self._sample_ms.append(item.ms)
            self.known += item.pose is not None
            self._valid_counts.append(self.known)
            self._cost += perf_counter() - started
            self.duration_ms = max(self.duration_ms, item.ms)
            self.total_frames = max(self.total_frames, i)
            if item.event:
                self._signals.append(SimpleNamespace(ms=item.ms,index=i,event=item.event,
                                                     incident=item.incident,
                                                     diagnostic=getattr(item,'diagnostic',None)))
        elif i != self._samples[self._position]:
            raise RuntimeError("Шаг обработки изменился. Откройте запись заново.")
        self._position += 1
        if item.event in ("alert", "recovered"):
            self._active = item.event == "alert"
        item.measured = True
        self._last = item
        self._memo[i] = (_detached(item), self._active)
        self._memo.move_to_end(i)
        if len(self._memo) > self._limit:
            self._memo.popitem(last=False)
        return True

    def _image(self, i):
        # Для близких следующих кадров достаточно дочитать поток. Для произвольной
        # точки переходим к предшествующему ключевому кадру и сверяем точный PTS.
        t = self._times[i-1]
        try:
            if self._cap is None:
                self._cap = _source(self.path)
                self._cap.streams.video[0].codec_context.thread_count = 2
            stream = self._cap.streams.video[0]
            if self._secondary is None or not 0 < i-self._secondary_index <= 32:
                if self._secondary is not None:
                    self._secondary.close()
                    self._secondary = None
                stamp = self._first_pts + Fraction(max(0,t-1),1000)
                self._cap.seek(int(stamp / stream.time_base),stream=stream,backward=True)
                self._secondary = self._cap.decode(stream)
            for frame in self._secondary:
                self._alive()
                if frame.pts is None or frame.time_base is None:
                    break
                actual = round((frame.pts*frame.time_base-self._first_pts)*1000)
                if actual == t:
                    self._secondary_index = i
                    return frame.to_ndarray(format="bgr24")
                if actual > t:
                    break
        except (OSError,av.error.FFmpegError):
            pass
        # Для контейнеров без корректного индекса или с недоступной перемоткой.
        if self._secondary is not None:
            self._secondary.close()
            self._secondary = None
        with closing(media.video(self.path)) as raw:
            for index, ms, image in raw:
                self._alive()
                if index == i and ms == t:
                    return image
        raise ValueError("Не удалось восстановить исходный кадр по метке времени.")

    def _show(self, i, jump=False):
        pos = bisect_left(self._samples, i)
        if pos < self.measured and self._samples[pos] == i:
            if i not in self._memo:
                if self._position > pos:
                    self._rewind()
                while self._position <= pos:
                    if not self._advance():
                        raise ValueError("Не удалось восстановить историю.")
            if self._last and self._last.index == i:
                result = self._last
            else:
                item, active = self._memo[i]
                result = self.renderer(copy(item), self._image(i), getattr(item,"points",{}), active)
        else:
            # При ручном шаге доступны и кадры, которые не подавали модели.
            frame = self._image(i)
            result = SimpleNamespace(ms=self._times[i-1], index=i, measured=False,
                                     state="Между измерениями", posture="Между измерениями",
                                     frame=frame, original=frame, skeleton=np.full_like(frame,(37,23,11)),
                                     points={}, features={}, phase="unknown", event=None, incident=0,
                                     pose=None, quality=0., angle=None, speed=None, drop=None)
        self.index, self.ms = i, self._times[i-1]
        local_update=False
        if self._native:
            if jump:self.low.reset()
            if result.measured:
                # Только показанные измерения, без присвоения времени пропущенным при поиске кадрам.
                result=copy(result)
                result.features=dict(result.features)
                result.frame_features=result.features
                phase=result.phase
                prior_risk=result.risk_pending
                original_event=result.event
                fresh=result.ms>self._low_frontier
                self.low.apply(result,jump=jump,emit=fresh and not jump)
                if result.phase!=phase or prior_risk!=result.risk_pending:
                    self.renderer(result,result.original,result.points,result.fall_pending)
                local_update=not original_event and result.event and fresh and not jump
                self._low_frontier=max(self._low_frontier,result.ms)
        # Опережающее чтение для поиска границы не должно выдать сигнал из будущего.
        while self._to_emit < len(self._signals) and self._signals[self._to_emit].index <= i:
            e=copy(self._signals[self._to_emit])
            if self._native:e.incident=self.low.links.get(e.incident,e.incident)
            self._pending.append(e)
            self._to_emit += 1
        if local_update:
            self._pending.append(SimpleNamespace(ms=result.ms,index=i,event=result.event,
                incident=result.incident,low_ms=result.low_ms,low_demo=result.low_demo,
                low_threshold_ms=result.low_threshold_ms,diagnostic=None))
        return result

    def next_frame(self):
        self._alive()
        pos = bisect_right(self._samples, self.index)
        while pos >= self.measured and not self._exhausted:
            self._advance()
        return self._show(self._samples[pos]) if pos < self.measured else None

    def step(self, delta=1):
        self._alive()
        i = max(1, self.index + int(delta))
        while len(self._times) < i and not self._exhausted:
            self._advance()
        return self._show(min(i,len(self._times)),jump=True) if self._times else None

    def seek(self, ms):
        """Ближайшее предшествующее измерение, без показа более поздней позы."""
        self._alive()
        t = max(0, int(ms))
        while not self._exhausted and (not self.measured or self.processed_ms < t):
            self._advance()
        if not self.measured:
            return None
        pos = max(0,bisect_right(self._sample_ms,t)-1)
        return self._show(self._samples[pos],jump=True)

    def restart(self):
        return self.seek(0)

    def _export_stream(self, stop):
        # Свой декодер и детектор. Экспорт не влияет на состояние просмотра и не пишет в журнал.
        with closing(media.video(self.path)) as raw:
            def frames():
                for frame in raw:
                    _check(stop)
                    yield frame
            forecast=pipeline.process(frames(),low_options=self._low_options) if self._native else self.analyzer(frames())
            for item in forecast:
                _check(stop)
                yield item

    def export_csv(self, path, stop=None):
        """Одна строка на измеренный момент. Нет значения — пустое поле, не ноль."""
        stop = stop or self.stop
        count = 0
        with _output(path, ".csv", self.path) as tmp:
            with tmp.open("w",encoding="utf-8-sig",newline="") as out:
                writer = csv.writer(out, delimiter=";")
                from motion import NAMES
                writer.writerow(["Кадр","Время, мс","Поза доступна","Надёжность точек",
                                 "Положение","Состояние","Событие","№ эпизода","Угол, °",
                                 "Спуск таза, L","Скорость, L/с",*NAMES,"Все признаки JSON",
                                 "Ключевые точки JSON (x, y, оценка)"])
                with closing(self._export_stream(stop)) as observations:
                    for item in observations:
                        info = _features(item, NAMES)
                        writer.writerow([item.index, item.ms, int(item.pose is not None),
                                         getattr(item,"quality",None), getattr(item,"posture",""), item.state,
                                         item.event, item.incident or None, item.angle, item.drop, item.speed,
                                         *[info.get(k) for k in NAMES], _json(info),
                                         _json(getattr(item,"points",{}))])
                        count += 1
            _check(stop)
            if not count:
                raise ValueError("В записи нет измерений для экспорта.")
        return count

    def export_video(self, path, mode="overlay", stop=None):
        """Без звука. Каждый рассчитанный кадр показывается до следующей исходной метки."""
        stop = stop or self.stop
        if mode not in ("overlay", "privacy"):
            raise ValueError("Выберите видео с разметкой или приватный режим.")
        with _output(path, ".mp4", self.path) as tmp:
            with closing(self._export_stream(stop)) as observations:
                n = _write_mp4(tmp, observations, mode, stop)
            _check(stop)
        return n


def _json(obj):
    def default(value):
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, np.generic):
            return value.item()
        raise ValueError("Неизвестный тип признака")
    return json.dumps(obj, ensure_ascii=False, default=default, separators=(",",":"))


def _features(item, names):
    info = dict(getattr(item,"features",None) or {})
    vector = getattr(item,"vector",None)
    if vector is not None and len(vector)==len(names):
        for k,v in zip(names, vector):
            info.setdefault(k,v)
    return info


def _caption(item, mode):
    from PIL import Image,ImageFont,ImageDraw
    from journal import EVENTS
    scene = item.skeleton if mode=="privacy" else item.frame
    if scene is None:
        raise ValueError("Нет изображения указанного режима.")
    h,w = scene.shape[:2]
    # Полоса добавляется к кадру, не перекрывая человека.
    width = max(480, w + w%2)
    font_size = max(15,min(32,width//40))
    bar = 2*font_size
    image = Image.new("RGB",(width,h+h%2+bar),(11,23,37))
    image.paste(Image.fromarray(cv2.cvtColor(scene,cv2.COLOR_BGR2RGB)),((width-w)//2,0))
    try:
        font = ImageFont.truetype("segoeui.ttf",font_size)
    except OSError:
        font = ImageFont.truetype("DejaVuSans.ttf",font_size)
    text = EVENTS.get(item.event, getattr(item,"posture",None) or item.state)
    time = f"{item.ms//60000:02d}:{item.ms//1000%60:02d},{item.ms%1000:03d}"
    label = f"{time}    {text}"
    if item.incident:
        label += f"    № {item.incident}"
    while font.getlength(label) > width-24 and font.size > 10:
        font = font.font_variant(size=font.size-1)
    ImageDraw.Draw(image).text((12,h+bar//2),label,anchor="lm",font=font,
                               fill="#FF8A78" if item.event=="alert" else "#F3F8FC")
    return cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2BGR)


def _write_mp4(tmp, observations, mode, stop):
    """Переменный шаг кадров. Проверка полного декодирования и всех времён до публикации."""
    time_base = Fraction(1,1000)
    expected = array("q")
    with av.open(str(tmp), "w") as out:
        for item in observations:
            _check(stop)
            pixels = _caption(item, mode)
            if not expected:
                first = item.ms
                shape = pixels.shape
                # Начальная оценка частоты используется только контейнером.
                # Длительность показа каждого измерения задаёт разность PTS.
                stream = out.add_stream("libx264", rate=15)
                codec = stream.codec_context
                codec.width,codec.height,codec.pix_fmt = shape[1],shape[0],"yuv420p"
                stream.time_base = codec.time_base = time_base
                codec.options = {"preset":"veryfast","crf":"18"}
                codec.thread_count = 1
            if pixels.shape != shape:
                raise ValueError("Разрешение кадров меняется по ходу видео.")
            t = item.ms-first
            if expected and t<=expected[-1]:
                raise ValueError("Время кадра должно возрастать.")
            expected.append(t)
            frame = av.VideoFrame.from_ndarray(pixels, format="bgr24")
            frame.time_base = time_base
            frame.pts = t
            for packet in stream.encode(frame):
                out.mux(packet)
        if not expected:
            raise ValueError("Нет кадров для вывода.")
        for packet in stream.encode(None):
            out.mux(packet)
    with av.open(str(tmp)) as check:
        count = 0
        for frame in check.decode(video=0):
            _check(stop)
            if count >= len(expected) or frame.pts is None or round(frame.pts*frame.time_base*1000)!=expected[count]:
                raise IOError("Не совпадают временные метки видеоролика.")
            count += 1
        if count != len(expected):
            raise IOError("Не все кадры записались в MP4.")
    return count

