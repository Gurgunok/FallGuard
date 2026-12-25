"""URFD, камера 0. Повторяемая загрузка и проверка RGB без сторонних пакетов.

Данные Миха́ла Кемпского (Michał Kępski), University of Rzeszow.
CC BY-NC-SA 4.0, только для некоммерческого академического применения.
Источник и обязательная ссылка на статью приведены в паспорте.
"""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

from arguments import Parser
import csv
import hashlib
import re
import shutil
import struct
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "input" / "video" / "URFD"
LOG = ROOT / "evidence" / "acquisition"
SITE = "https://fenix.ur.edu.pl/mkepski/ds/"
MSK = timezone(timedelta(hours=3))
NAMES = [f"{c}-{i:02d}" for i in range(1, 41) for c in ("fall", "adl")
         if c == "adl" or i <= 30]
LABELS = ["urfall-cam0-falls.csv", "urfall-cam0-adls.csv"]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(url, part):
    """Докачка по диапазону, с перезапуском при неподдерживаемом Range."""
    offset = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    try:
        response = urlopen(Request(url, headers=headers), timeout=75)
    except HTTPError as exc:
        if exc.code == 416 and offset:
            part.unlink()
        raise
    with response as r:
        if r.status == 206:
            fmt = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", ""))
            check(fmt and int(fmt[1]) == offset, "Неверное начало диапазона")
            total = int(fmt[3])
        else:
            check(r.status == 200, f"HTTP {r.status}")
            offset = 0
            total = int(r.headers.get("Content-Length", 0))
        with part.open("ab" if offset else "wb") as stream:
            shutil.copyfileobj(r, stream, 1024 * 256)
        if total and part.stat().st_size != total:
            raise OSError("Ответ получен не полностью")


def obtain(path, validate, offline, previous):
    """Существующий исправный файл проверяется локально, без HTTP-запроса."""
    def verified(file):
        checksum = digest(file)
        known = previous.get(path.name)
        check(not known or checksum == known, "SHA-256 отличается от локального эталона")
        return validate(file), checksum

    if path.exists():
        try:
            return (*verified(path), "кэш")
        except (ValueError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
            print(f"{path.name}: повторная проверка не пройдена ({exc})", flush=True)
            if offline:
                raise
    check(not offline, f"Нет проверенного файла {path.name}")
    tmp = path.with_suffix(path.suffix + ".part")
    for attempt in range(4):
        try:
            fetch(SITE + "data/" + path.name, tmp)
            try:
                value, checksum = verified(tmp)
            except (ValueError, zipfile.BadZipFile, zlib.error, EOFError):
                tmp.unlink(missing_ok=True)
                raise
            tmp.replace(path)
            return value, checksum, "сеть"
        except (OSError, ValueError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
            print(f"{path.name}: попытка {attempt + 1}, {exc}", flush=True)
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def synchronization(path):
    samples = {}
    with path.open(encoding="utf-8-sig", newline="") as src:
        for r in csv.reader(src):
            check(len(r) >= 2, "Нужны номер кадра и временная метка")
            number, ms = int(r[0]), int(r[1])
            check(number == len(samples) + 1, "Нарушена нумерация кадров")
            check(ms > samples.get(number - 1, -1), f"Нарушен порядок времени в кадре {number}")
            samples[number] = ms
    check(len(samples) >= 2, "Слишком короткий ряд")
    return samples


def postures(path):
    labels = defaultdict(dict)
    prefix = "fall-" if "falls" in path.name else "adl-"
    with path.open(encoding="utf-8-sig", newline="") as src:
        for row in csv.reader(src):
            check(len(row) == 11, "Ожидалось 11 столбцов признаков глубины")
            name, number, label = row[0], int(row[1]), int(row[2])
            check(name in NAMES and name.startswith(prefix), "Неизвестный ряд")
            check(number not in labels[name] and number > 0, "Некорректный индекс метки")
            check(label in (-1, 0, 1), "Неизвестный класс позы")
            labels[name][number] = label
    check(set(labels) == {s for s in NAMES if s.startswith(prefix)}, "Пропущен ряд меток")
    return labels


def unpack(file, name):
    """Проверка CRC в ZipFile.read, структуры PNG и каждого файла на диске."""
    stem = name + "-cam0-rgb"
    out = DATA / "processed" / stem
    out.mkdir(exist_ok=True)
    frames = set()
    sizes = set()
    corrected = 0
    with zipfile.ZipFile(file) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            match = re.fullmatch(rf"{stem}/{stem}-(\d{{3}})\.png", info.filename)
            check(match, f"Неожиданное имя в архиве {info.filename}")
            i = int(match[1])
            check(i not in frames and i > 0, f"Неверный номер кадра {i}")
            check(info.file_size < 8 * 1024 * 1024, "Слишком большой кадр")
            frames.add(i)
            raw = z.read(info)
            check(raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                  and raw.endswith(b"IEND\xaeB`\x82"), f"Структура PNG, кадр {i}")
            w, h, depth, mode = struct.unpack(">IIBB", raw[16:26])
            check(depth == 8 and mode == 2, f"Нужен RGB8, кадр {i}")
            sizes.add(f"{w}×{h}")
            dest = out / f"{stem}-{i:03}.png"
            if not dest.is_file() or dest.read_bytes() != raw:
                temp = dest.with_suffix(".png.tmp")
                temp.write_bytes(raw)
                check(temp.read_bytes() == raw, "Ошибка записи PNG")
                temp.replace(dest)
                corrected += 1
    check(frames and len(sizes) == 1, "Пустой ряд или меняющееся разрешение")
    return frames, sizes.pop(), corrected


def sequence(name, labels, offline, previous):
    sync = DATA / "annotations" / f"{name}-data.csv"
    rgb = DATA / "raw" / f"{name}-cam0-rgb.zip"
    times, sc, source_sync = obtain(sync, synchronization, offline, previous)
    (ids, size, written), rc, source_rgb = obtain(
        rgb, lambda f: unpack(f, name), offline, previous)
    # В опубликованном adl-37 последние 20 кадров не имеют временной метки.
    # Ничего не интерполируем. Другие несовпадения требуют отдельного разбора.
    issue = ""
    if name == "adl-37" and ids == set(range(1, 351)) and set(times) == set(range(1, 331)):
        issue = "У кадров 331–350 нет времени, в расчёт входят только 1–330"
        print(f"ПРЕДУПРЕЖДЕНИЕ {name}: {issue}", flush=True)
    else:
        check(ids == set(times), f"Различаются индексы PNG ({len(ids)}) и времени ({len(times)})")
    expected = {f"{rgb.stem}-{i:03}.png" for i in ids}
    actual = {f.name for f in (DATA / "processed" / rgb.stem).glob("*.png")}
    check(expected == actual, "Лишние файлы в папке кадров, требуется ручная проверка")
    steps = [times[i] - times[i-1] for i in sorted(times) if i > 1]
    classes = Counter(labels.values())
    orient = {}
    for c, key in [(0, "transition"), (1, "lying")]:
        i = min((n for n, lab in labels.items() if lab == c), default=None)
        orient[f"first_{key}_id"] = i
        orient[f"first_{key}_ms"] = times.get(i)
    row = dict(sequence=name, frames=len(ids), resolution=size,
               start_ms=times[1], end_ms=times[max(times)],
               duration_ms=times[max(times)]-times[1], min_dt_ms=min(steps), max_dt_ms=max(steps),
               sync_rows=len(times), rgb_without_time=len(ids-times.keys()),
               time_without_rgb=len(times.keys()-ids), non_increasing=sum(d <= 0 for d in steps),
               note=issue, timed_frames=len(ids & times.keys()),
               depth_without_time=len(labels.keys()-times.keys()),
               gaps_over_50_ms=sum(d > 50 for d in steps),
               depth_rows=len(labels), unmatched_depth=len(labels.keys()-ids),
               no_depth=len(ids-labels.keys()), non_lying=classes[-1], transition=classes[0],
               lying=classes[1], **orient, zip_bytes=rgb.stat().st_size,
               download_msk=datetime.fromtimestamp(rgb.stat().st_mtime, MSK).isoformat(timespec="seconds"))
    print(f"{name}: {source_rgb}, метки времени — {source_sync}, "
          f"PNG {len(ids)}, записано {written}, без метки глубины {row['no_depth']}", flush=True)
    return row, {sync.name: sc, rgb.name: rc}


def report(rows, tag):
    file = LOG / f"alignment_{tag}.csv"
    with file.open("w", newline="", encoding="utf-8-sig") as dst:
        wr = csv.DictWriter(dst, fieldnames=rows[0].keys())
        wr.writeheader()
        wr.writerows(rows)
    print(f"Проверено рядов — {len(rows)}, кадров — {sum(r['frames'] for r in rows)}, "
          f"из них со временем — {sum(r['timed_frames'] for r in rows)}. "
          f"Сводка {file.relative_to(ROOT)}", flush=True)


def main():
    p = Parser(description="URFD, камера 0. По умолчанию первые 10 падений и 10 бытовых сцен.")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="все 70 рядов")
    group.add_argument("--sequence", nargs="+", metavar="РЯД", help="например fall-01 adl-01", choices=NAMES)
    p.add_argument("--offline", action="store_true", help="только проверка и распаковка локального кэша")
    p.add_argument("--workers", type=int, default=3, choices=range(1, 5), help="число параллельных задач")
    args = p.parse_args()
    names = list(dict.fromkeys(args.sequence)) if args.sequence else NAMES if args.all else NAMES[:20]
    tag = "subset" if args.sequence else "all" if args.all else "initial"
    for folder in ["raw", "processed", "annotations", "demo"]:
        (DATA / folder).mkdir(parents=True, exist_ok=True)
    LOG.mkdir(parents=True, exist_ok=True)
    checksum_file = LOG / "sha256.txt"
    previous = {}
    if checksum_file.exists():
        for line in checksum_file.read_text(encoding="utf-8").splitlines():
            checksum, key = line.split("  ", 1)
            previous[key] = checksum
    known = previous.copy()
    labels = {}
    for filename in LABELS:
        path = DATA / "annotations" / filename
        values, known[filename], source = obtain(path, postures, args.offline, previous)
        print(f"{filename}: {source}, {len(values)} рядов", flush=True)
        labels.update(values)
    rows = []
    with ThreadPoolExecutor(args.workers) as pool:
        tasks = {pool.submit(sequence, name, labels[name], args.offline, previous): name for name in names}
        for job in as_completed(tasks):
            try:
                row, checksums = job.result()
            except Exception as exc:
                print(f"ОШИБКА {tasks[job]}: {exc}", flush=True)
                continue
            rows.append(row)
            known.update(checksums)
            tmp = checksum_file.with_suffix(".tmp")
            tmp.write_text("".join(f"{known[k]}  {k}\n" for k in sorted(known)), encoding="utf-8")
            tmp.replace(checksum_file)
    if rows:
        report(sorted(rows, key=lambda row: row["sequence"]), tag)
    return int(len(rows) != len(names))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
