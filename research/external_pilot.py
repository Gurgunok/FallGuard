"""Выбор только OF-Synthetic train из опубликованных CSV и неизменяемого TAR."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import csv
import hashlib
import tarfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from research.external_download import OF, OF_TAR, OF_SIZE, HF, LOG, grab, require, init, sha256

# Границы полных записей TAR версии 83572a37. Все смещения кратны 512.
BLOCKS = {"lie_down": (1024, 96), "stand_up": (1046974976, 96),
          "fall": (4295415808, 160), "sit_down": (5368823808, 96)}


def blocks():
    def fetch(name):
        start, mib = BLOCKS[name]
        end = start + mib*1024**2
        prefix = OF_TAR.with_suffix(".tar.part")
        if OF_TAR.exists() or (prefix.exists() and prefix.stat().st_size >= end):
            return
        grab(HF + OF_TAR.relative_to(OF).as_posix(), OF / "ranges" / f"{name}.bin", start, end, OF_SIZE)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(fetch, BLOCKS))


def metadata():
    labels = defaultdict(list)
    with (OF / "labels/of-syn.csv").open("r", encoding="utf-8-sig", newline="") as src:
        for r in csv.DictReader(src):
            require(r["dataset"] == "of-syn" and 0 <= int(r["label"]) < 16, "Недопустимый код OF-Syn")
            labels[r["path"]].append(r)
    parts = {}
    for split in ("train", "val", "test"):
        with (OF / f"splits/syn/random/{split}.csv").open("r", encoding="utf-8-sig", newline="") as src:
            for r in csv.DictReader(src):
                require(r["path"] not in parts, "Повтор между частями OF-Syn")
                parts[r["path"]] = split
    require(len(parts) == 12000 and set(parts) == set(labels), "Неполная разметка OF-Syn")
    return labels, parts


def members(category, archive=OF_TAR):
    start, mib = BLOCKS[category]
    stop = start + mib*1024**2
    path = archive
    if not path.exists():
        path = OF_TAR.with_suffix(".tar.part")
        if not path.exists() or path.stat().st_size < stop:
            path = OF / "ranges" / f"{category}.bin"
            start, stop = 0, stop-start
    require(path.exists() and path.stat().st_size >= stop, f"Нужны данные OF-Syn {category}")
    with path.open("rb") as f:
        f.seek(start)
        while f.tell() + 512 <= stop:
            info = tarfile.TarInfo.frombuf(f.read(512), "utf-8", "strict")
            if f.tell() + info.size > stop:
                break
            if info.isfile() and info.name.endswith(".mp4"):
                name = info.name.removeprefix("./").removesuffix(".mp4")
                require(name.startswith(category + "/"), "Неожиданная структура OF-Syn")
                yield name, (path, f.tell(), info.size)
            f.seek((info.size + 511)//512*512, 1)


def of_selection(archive=OF_TAR):
    labels, parts = metadata()
    adults = {"young_adults_18_34", "middle_aged_35_64", "elderly_65_plus"}
    for category, count, code in (("fall", 20, 1), ("lie_down", 8, 5), ("stand_up", 6, 7), ("sit_down", 6, 3)):
        candidates = {}
        for name, location in members(category, archive):
            if parts[name] != "train":
                continue
            segments = labels[name]
            if segments[0]["age_group"] not in adults:
                continue
            codes = [int(s["label"]) for s in segments]
            if code not in codes or 9 in codes:
                continue
            if code == 1 and codes.count(1) != 1:
                continue
            if code != 1 and (1 in codes or 2 in codes):
                continue
            candidates[name] = location
        require(len(candidates) >= count, f"Недостаточно доступных примеров {category}")
        ordered = sorted(candidates, key=lambda x: hashlib.sha256(f"FallGuard-2026-{x}".encode()).digest())
        for name in ordered[:count]:
            yield name, candidates[name]


def of_extract(archive=OF_TAR):
    outputs = {}
    for name, (file, pos, size) in of_selection(archive):
        require(".." not in name and len(name.split("/")) == 2, "Неверное имя OF-Syn")
        dest = OF / "video" / (name + ".mp4")
        dest.parent.mkdir(exist_ok=True, parents=True)
        with file.open("rb") as source:
            source.seek(pos)
            raw = source.read(size)
        require(len(raw) == size and raw[4:8] == b"ftyp", "Неверный контейнер OF-Syn")
        if not dest.exists() or dest.read_bytes() != raw:
            dest.write_bytes(raw)
        outputs[name] = sha256(dest)
    require(len(outputs) == len(set(outputs.values())) == 40, "Повтор OF-Syn")
    verified = LOG / "omni_pilot_sha256.txt"
    text = "".join(f"{h}  {n}\n" for n, h in sorted(outputs.items()))
    if verified.exists():
        require(verified.read_text("utf8") == text, "Не совпала контрольная сумма пилота")
    verified.write_text(text, encoding="utf8")
    print("Извлечено OF-Synthetic train:", len(outputs))


if __name__ == "__main__":
    from arguments import Parser
    Parser(description=__doc__).parse_args()
    init()
    blocks()
    of_extract()
