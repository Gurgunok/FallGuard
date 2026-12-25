"""Автономный анализ локальной папки. Уведомления и запись в журнал отсутствуют."""
from contextlib import closing
import csv
from pathlib import Path
from time import perf_counter

from journal import _safe_cell
import media
import pipeline
from playback import Cancelled, _check, _output


EXTENSIONS = {".mp4", ".avi", ".mkv", ".mov", ".webm", ".m4v", ".mpg", ".mpeg",
              ".mts", ".m2ts", ".wmv"}


def _process(frames):
    yield from pipeline.process(frames, visual=False)


def analyze_file(path, stop=None, *, analyzer=None):
    """Результат по всей записи. None означает, что измерений недостаточно либо произошла ошибка."""
    path = Path(path)
    start = perf_counter()
    first = last = first_ms = None
    samples = known = incidents = count = 0

    def frames():
        nonlocal first, last, count
        with closing(media.video(path)) as raw:
            for i,t,frame in raw:
                _check(stop)
                if first is None:
                    first = t
                last = t
                count += 1
                yield i,t,frame

    error = ""
    try:
        _check(stop)
        with closing(frames()) as source:
            for r in (analyzer or _process)(source):
                _check(stop)
                samples += 1
                known += r.pose is not None
                if r.event=="alert":
                    if first_ms is None:
                        first_ms = r.ms
                    incidents += 1
        if not samples:
            error = "Нет кадров для анализа"
    except Cancelled:
        raise
    except (ValueError, RuntimeError, FileNotFoundError) as ex:
        # В таблицу не помещаем URL, трассировки и абсолютные пути библиотек.
        message = str(ex)
        error = message if message and "А" <= message[0].upper() <= "Я" and len(message)<=200 else (
            "Не удалось выполнить анализ. Проверьте декодер и модель.")
    except Exception:
        error = "Не удалось обработать файл. Проверьте формат и состояние модели."
    seconds = perf_counter() - start
    detected = None if error or known==0 else bool(incidents)
    return dict(filename=path.name, duration_ms=last-first if first is not None and not error else None,
                detected=detected, first_ms=first_ms, incidents=incidents,
                pose_ratio=known/samples if samples else 0., seconds=seconds, error=error,
                frames=count, samples=samples, known=known, fps=samples/seconds if seconds else None)


def analyze_folder(folder, stop=None, on_row=None, *, analyzer=None):
    directory = Path(folder)
    if not directory.is_dir():
        raise ValueError("Укажите существующую папку с видео.")
    files = sorted((p for p in directory.iterdir() if p.is_file() and
                    p.suffix.lower() in EXTENSIONS and not p.name.startswith(".fallguard-")),
                   key=lambda p:p.name.casefold())
    results = []
    for path in files:
        try:
            row = analyze_file(path, stop=stop, analyzer=analyzer)
        except Cancelled:
            break
        results.append(row)
        if on_row is not None:
            on_row(row)
    return results


def describe(row):
    if row["error"]:
        return "Ошибка"
    if row["detected"] is None:
        return "Недостаточно данных"
    return "Возможное падение" if row["detected"] else "Тревог нет"


def export_csv(path, rows):
    """Каждый файл в отдельной строке. Ноль эпизодов не означает, что человек в безопасности."""
    count = 0
    with _output(path,".csv") as tmp:
        with tmp.open("w",encoding="utf-8-sig",newline="") as out:
            writer = csv.writer(out,delimiter=";")
            writer.writerow(["Файл","Продолжительность, мс","Результат","Первый сигнал, мс",
                             "Тревог","Поза доступна, %","Обработка, с","Прочитано кадров",
                             "Измерений","Поз","Измерений/с","Ошибка"])
            for r in rows:
                writer.writerow([_safe_cell(r["filename"]),r["duration_ms"],describe(r),r["first_ms"],
                                 r["incidents"],round(r["pose_ratio"]*100,3) if r.get("samples") else "",
                                 round(r["seconds"],5), r.get("frames"),r.get("samples"),r.get("known"),
                                 round(r["fps"],3) if r.get("fps") else "",_safe_cell(r["error"])])
                count += 1
    return count
