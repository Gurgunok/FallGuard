"""Декодирование несжатого AVI RIFF/DIB 24 без передачи потока декодеру OpenCV."""
import struct
from pathlib import Path

import numpy as np


def _chunks(f, start, end):
    offset = start
    while offset + 8 <= end:
        f.seek(offset)
        name, size = struct.unpack("<4sI", f.read(8))
        if offset + 8 + size > end:
            raise ValueError("Повреждён заголовок RIFF")
        yield name, offset+8, size
        offset += 8 + size + size % 2


def _video_info(f, start, end, number):
    codec, bitmap = None, None
    for kind, data, size in _chunks(f, start, end):
        f.seek(data)
        if kind == b"strh" and size >= 48:
            hdr = struct.unpack("<4s4sIHH8I", f.read(48))
            if hdr[0] != b"vids":
                return None
            codec = hdr[1]
            scale, rate, origin, length = hdr[6:10]
        if kind == b"strf" and size >= 40:
            bitmap = struct.unpack("<IiiHHIIiiII", f.read(40))
    if codec is None or bitmap is None:
        return None
    if codec not in (b"DIB ", b"RGB ", bytes(4)) or bitmap[3:6] != (1, 24, 0):
        return None
    w, h = bitmap[1:3]
    if not (0 < w <= 8192 and 0 < abs(h) <= 8192 and 0 < scale <= rate <= 1000*scale and length > 0):
        raise ValueError("Недопустимые параметры DIB")
    return number, w, h, scale, rate, origin, length


def _header(path):
    file = Path(path)
    if file.suffix.lower() != ".avi":
        return None
    info, movie = None, None
    with file.open("rb") as f:
        hdr = f.read(12)
        if len(hdr) != 12 or hdr[:4] != b"RIFF" or hdr[8:] != b"AVI ":
            return None
        end = struct.unpack_from("<I", hdr, 4)[0] + 8
        if end > file.stat().st_size:
            raise ValueError("Неполный файл RIFF")
        for kind, offset, size in _chunks(f, 12, end):
            if kind != b"LIST" or size < 4:
                continue
            f.seek(offset)
            ident = f.read(4)
            if ident == b"hdrl":
                stream = 0
                for code, begin, length in _chunks(f, offset+4, offset+size):
                    f.seek(begin)
                    if code == b"LIST" and f.read(4) == b"strl":
                        info = _video_info(f, begin+4, begin+length, stream)
                        if info:
                            break
                        stream += 1
            elif ident == b"movi":
                movie = (offset+4, offset+size)
    if info is not None and movie is None:
        raise ValueError("В AVI нет блока movi")
    return (*info, movie) if info else None


def is_dib(path):
    return _header(path) is not None


def _media(f, begin, end):
    for kind, offset, size in _chunks(f, begin, end):
        if kind == b"LIST":
            f.seek(offset)
            if f.read(4) == b"rec ":
                yield from _chunks(f, offset+4, offset+size)
        else:
            yield kind, offset, size


def frames(path):
    """Номер с единицы, мс с начала видеоряда и изображение BGR без аудиоданных."""
    header = _header(path)
    if not header:
        raise ValueError("Требуется AVI с несжатым DIB 24")
    stream, w, h, scale, rate, origin, total, movie = header
    prefix = f"{stream:02}".encode("ascii")
    stride = (3*w+3)//4*4
    n = 0
    with Path(path).open("rb") as f:
        for code, offset, size in _media(f, *movie):
            if code not in (prefix+b"db", prefix+b"dc"):
                continue
            if size != stride * abs(h):
                raise ValueError("Ошибка размера кадра DIB")
            f.seek(offset)
            raw = f.read(size)
            if len(raw) != size:
                raise ValueError("Не удалось прочитать кадр DIB")
            pix = np.frombuffer(raw, np.uint8).reshape(abs(h), stride)[:, :3*w].reshape(abs(h), w, 3)
            if h > 0:
                pix = pix[::-1]
            # Метки AVI определяются dwScale/dwRate. dwStart вычитается для отсчёта от первого кадра.
            ms = round(n * 1000 * scale / rate)
            n += 1
            yield n, ms, pix.copy()
    if n != total:
        raise ValueError(f"В заголовке AVI указано кадров {total}, прочитано {n}")
