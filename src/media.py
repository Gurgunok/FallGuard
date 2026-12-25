"""Временная шкала и ввод. Для URFD используются только кадры с известным временем."""
import csv
from pathlib import Path
import cv2
import numpy as np
from model import ROOT

DATA = ROOT / 'input/video/URFD'


def times(file):
    with open(file, encoding='utf-8-sig', newline='') as f:
        rows = [(int(r[0]), int(r[1])) for r in csv.reader(f) if r]
    if not rows or len(dict(rows)) != len(rows) or rows[0][1] < 0 or any(
        a >= c or b >= d for (a, b), (c, d) in zip(rows, rows[1:])
    ):
        raise ValueError(f'Некорректная шкала времени в {Path(file).name}')
    return dict(rows)


def pngs(name, base=DATA):
    folder = base / 'processed' / (name + '-cam0-rgb')
    clock = times(base / 'annotations' / (name + '-data.csv'))
    seen = 0
    for p in sorted(folder.glob('*.png'), key=lambda p: int(p.stem.split('-')[-1])):
        idx = int(p.stem.split('-')[-1])
        if idx not in clock:
            continue
        frame = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError('Не читается ' + p.name)
        seen += 1
        yield idx, clock[idx], frame
    if not seen:
        raise ValueError('Нет синхронизированных кадров ' + name)


def video(path):
    """Файлы читаются по встроенным PTS. Произвольный соседний CSV никогда не меняет прогноз."""
    import av
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError('Нет файла ' + path.name)
    n=0
    base=None
    previous=-1
    try:
        # Используется один декодер для всех расширений, в том числе AVI с несжатым DIB.
        with av.open(str(path),options={'protocol_whitelist':'file'}) as container:
            if not container.streams.video:
                raise ValueError('В файле нет видеодорожки.')
            stream=container.streams.video[0]
            stream.codec_context.thread_count=2
            for n,frame in enumerate(container.decode(stream),1):
                if frame.pts is None or frame.time_base is None:
                    raise ValueError(f'Отсутствует метка показа кадра {n}.')
                stamp=frame.pts*frame.time_base
                if base is None:
                    base=stamp
                t=round((stamp-base)*1000)
                if t<=previous:
                    raise ValueError(f'Метки показа не возрастают, кадр {n}.')
                previous=t
                yield n,t,frame.to_ndarray(format='bgr24')
    except (av.error.FFmpegError,OSError) as exc:
        raise ValueError('Видео не удалось прочитать. Проверьте кодек и целостность файла.') from exc
    if not n:
        raise ValueError('Нет кадров для анализа.')


def convert(name, base=DATA):
    dest = base / 'demo' / (name + '.mp4')
    dest.parent.mkdir(parents=True, exist_ok=True)
    stream = None
    clock = []
    try:
        for i, t, frame in pngs(name, base):
            if stream is None:
                stream = cv2.VideoWriter(str(dest), cv2.VideoWriter_fourcc(*'mp4v'), 30, frame.shape[1::-1])
                if not stream.isOpened():
                    raise RuntimeError('Не удалось начать запись MP4')
            stream.write(frame)
            clock.append((len(clock)+1, t, i))
    finally:
        if stream is not None:
            stream.release()
    with dest.with_suffix('.csv').open('w', newline='', encoding='utf-8') as f:
        csv.writer(f).writerows(clock)
    print(name, sum(1 for _ in video(dest)), 'кадров проверено')


if __name__ == '__main__':
    from arguments import Parser
    parser = Parser(description='Подготовка учебных MP4 из цветных кадров URFD.')
    parser.add_argument('sequences', nargs='*', metavar='РЯД', help='например fall-12 adl-01')
    for seq in parser.parse_args().sequences or ['fall-01', 'adl-01']:
        convert(seq)
