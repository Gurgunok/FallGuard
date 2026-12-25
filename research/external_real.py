"""Независимая проверка на CAUCAFall v4. Получение записей и разметки без вычисления признаков."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

from arguments import Parser
import json
import os
import subprocess
import zipfile
import zlib
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from research.external import read_csv, save_csv, base, decode, frames
from research.external_download import ROOT, LOG, HF_COMMIT, init, require, grab, ZipWindow, annotation, sha256

REAL = ROOT / "data_external/CAUCAFall"
ZIP = REAL / "Dataset CAUCAFall.zip"
SIZE = 8326349365
SITE = "https://data.mendeley.com/datasets/7w7fccy7ky/4"
URL = "https://data.mendeley.com/public-api/zip/7w7fccy7ky/download/4"
LIST = LOG / "cauca_test.csv"


def public_link():
    # Mendeley отдаёт стандартный HTTP 302 на подписанный URL для GET.
    # URL живёт только в памяти процесса, не попадает в консоль и протоколы.
    cmd = ["curl.exe" if os.name == "nt" else "curl", "-fsS", "--max-time", "25",
           "-o", os.devnull, "-w", "%{redirect_url}", URL]
    link = subprocess.run(cmd, check=True, capture_output=True).stdout.decode().strip()
    parsed = urlparse(link)
    require(parsed.scheme == "https" and parsed.hostname.endswith(".amazonaws.com"),
            "Неожиданное перенаправление Mendeley")
    return link


def partitions(offline=False):
    def load(fn):
        return read_csv(annotation(fn, offline))
    labels = defaultdict(list)
    for r in load("labels/caucafall.csv"):
        require(r["dataset"] == "caucafall", "Недопустимый источник")
        labels[r["path"]].append(r)
    split, subjects = {}, {}
    for part in ("train", "val", "test"):
        for r in load(f"splits/cs/caucafall/{part}.csv"):
            path = r["path"]
            require(path in labels and path not in split, "Пересечение событий")
            subject = labels[path][0]["subject"]
            require(subjects.setdefault(subject, part) == part, "Пересечение участников")
            split[path] = part
    require(len(labels) == 100 and Counter(split.values()) == {"train": 69, "val": 9, "test": 19},
            "Изменился состав официальных списков")
    return labels, split


def table(offline=False):
    labels, parts = partitions(offline)
    rows = []
    for path, records in sorted(labels.items()):
        stem = Path(path).name
        subject = records[0]["subject"]
        part = parts.get(path, "unassigned")
        times = sorted([(int(r["label"]), round(float(r["start"])*1000), round(float(r["end"])*1000))
                        for r in records], key=lambda x: x[1])
        events = [t for t in times if t[0] == 1]
        row = base("CAUCAFall", "cauca-"+stem, "cauca-S"+subject, REAL / "test" / (stem+".avi"),
                   part, stem.rsplit("S", 1)[0], int(bool(events)), "", "PTS AVI")
        row.update(license="CC BY 4.0 (видео), CC BY-NC-SA 4.0 (разметка)", origin=SITE,
                   version="10.17632/7w7fccy7ky.4 + OmniFall "+HF_COMMIT,
                   segments=json.dumps(times, separators=(",", ":")), duration_ms=max(t[2] for t in times))
        if events:
            row.update(fall_start_ms=events[0][1], fall_end_ms=events[0][2])
        if part != "test":
            row["excluded"] = "вне официального cs test"
        else:
            require(subject in {"8", "9"} and len(events) <= 1, "Непредвиденная структура cs test")
            row["pilot"] = 1
        rows.append(row)
    return rows


def download(local=ZIP, offline=False):
    init()
    REAL.mkdir(exist_ok=True, parents=True)
    (REAL / "test").mkdir(exist_ok=True)
    rows = [r for r in table(offline) if r["split"] == "test"]
    directory = REAL / "directory.zip"
    link, view = None, None
    if not local.exists():
        if not offline:
            link = public_link()
            grab(link, directory, SIZE-4584030, SIZE, SIZE)
        require(sha256(directory) == "180487cca22beadbf7446f3f88e957e82bfbd4bc422783971be6893803a50613",
                "Не совпала версия каталога CAUCAFall")
        view = ZipWindow(directory.read_bytes(), size=SIZE)
    with zipfile.ZipFile(view or local) as z:
        entries = sorted(z.infolist(), key=lambda e: e.header_offset)
        stops = {a.filename: b.header_offset for a, b in zip(entries, entries[1:])}
        videos = {Path(e.filename).name: e for e in entries if e.filename.lower().endswith(".avi")}
        require(len(videos) == 100, "Версия архива отличается от v4")

        def acquire(row):
            output = ROOT / row["path"]
            member = videos[output.name]
            require(f"/Subject.{row['group'].split('S')[-1]}/" in member.filename,
                    "Не совпадает идентификатор участника")
            if output.exists() and zlib.crc32(output.read_bytes()) == member.CRC:
                return row, None
            if view:
                start = member.header_offset
                end = stops.get(member.filename, z.start_dir)
                require(0 < end-start < 5_000_000, "Неверная длина записи")
                block = REAL / "ranges" / (output.stem+".bin")
                if not offline:
                    grab(link, block, start, end, SIZE)
                return row, (start, block.read_bytes())
            return row, None

        with ThreadPoolExecutor(3) as pool:
            for row, chunk in pool.map(acquire, rows):
                dst = ROOT / row["path"]
                member = videos[dst.name]
                if chunk:
                    view.chunks[1] = chunk
                if not dst.exists() or zlib.crc32(dst.read_bytes()) != member.CRC:
                    dst.write_bytes(z.read(member))
                require(zlib.crc32(dst.read_bytes()) == member.CRC, "Ошибка CRC видео")
    for row in rows:
        expected = row["duration_ms"]
        decode(row)
        print(row["sequence"], row["frames"], row["fps"], row["duration_ms"], "разметка до", expected, flush=True)
    require(len({r["digest"] for r in rows}) == len(rows) == 19, "Повтор или неполный набор")
    save_csv(LIST, rows)


def pilot():
    """Единственная роль списка — оценка после фиксации алгоритма."""
    rows = read_csv(LIST)
    require(len(rows) == len({r["sequence"] for r in rows}) == 19
            and all(r["source"] == "CAUCAFall" and r["status"] == "decoded" and
                    r["split"] == "test" and not r["excluded"] for r in rows), "Проверка состава не пройдена")
    require({r["sequence"] for r in rows} == {r["sequence"] for r in table(True) if r["split"] == "test"},
            "Состав отличается от официального теста")
    return rows


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    p = Parser(description=__doc__)
    p.add_argument("--offline", action="store_true", help="проверить локальные файлы")
    p.add_argument("--archive", type=Path, help="импорт официального ZIP v4")
    args = p.parse_args()
    if args.archive:
        require(args.archive.is_file() and args.archive.stat().st_size == SIZE,
                "Нужен оригинальный ZIP CAUCAFall v4")
    download(args.archive or ZIP, args.offline)
    print("Тестовых записей CAUCAFall", len(pilot()))
