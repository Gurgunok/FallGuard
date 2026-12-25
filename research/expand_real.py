"""Раздельная подготовка частей Le2i cs. Не вычисляет позу и не вызывает детектор."""
import json
import re
import shutil
import time
import zipfile
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.request import urlopen

from research.expand import LOG, REAL, TEST_LIST, checkpoint, frames, reserve, test
from research.external import base, read_csv, save_csv
from research.external_download import HF, HF_COMMIT, ZipWindow, grab, require, sha256

SIZE = 9608701260
URL = "https://search-data.ubfc.fr/imvia/dl_data.php?file=101"
PAGE = "https://search-data.ubfc.fr/imvia/FR-13002091000019-2024-04-09_Fall-Detection-Dataset.html"
EXPECTED = {
    "labels/le2i.csv": "bb144196f7d384d2b5153022d73ea349132f428229986ce8183902a25e213132",
    "splits/cs/le2i/test.csv": "b7f5ca62ba341dac8899c27b62ab7171dd05762a7e7151150bdde60a64332e04",
    "splits/cs/le2i/train.csv": "b03d4d0aeb84dbe9e4302ae46a7c28840bba567731bff632b9d439852e8f3ffe",
    "splits/cs/le2i/val.csv": "91cfcfedd9c1d2a7216048d8dd6ff908c861fd24fdee4621d8222bb6594f8660",
    "zip_tail": "01e05c255b178a2fd4449619285bec5793cbc2b75137816646a24a2e49040602",
    "Coffee_room_01.zip": "d006457b07163cd0e6b1b50573ea6936e454532779632eba56135e6049e0900c",
    "Coffee_room_02.zip": "35b67be5c7f5a8df14a61a1bf6b06dc59605903e11073ac7f0baf66ccda38a3b",
    "Home_01.zip": "1ea2bd902db3f66815439fa1a6ebb77bfc04f6847d5673fe372c495c8c2d8a23",
    "Home_02.zip": "ab761f7dbab0afd71c22051fc09a2be8e8003f043033beb9ee11fb772aede61a",
    "Lecture_room.zip": "146e4edc2bb50d9ee66205bae15a01924b018ad2660a732448e3e819dee2b641",
    "Office.zip": "e204f11fd89527d5ff212529ffa99e9a54e49cfff3af45e83bb559f98c7eaa3d",
}


def partitions(offline):
    def load(fn):
        path = REAL / fn
        if not path.exists() and not offline:
            path.parent.mkdir(parents=True, exist_ok=True)
            with urlopen(HF + fn, timeout=30) as data:
                path.write_bytes(data.read())
        require(sha256(path) == EXPECTED[fn], "Другая версия метаданных Le2i")
        return read_csv(path)
    labels = defaultdict(list)
    for r in load("labels/le2i.csv"):
        require(r["dataset"] == "le2i", "Смешение источников")
        labels[r["path"]].append(r)
    assignments = {}
    people = {}
    for split in ("train", "val", "test"):
        for r in load(f"splits/cs/le2i/{split}.csv"):
            key = r["path"]
            require(key in labels and key not in assignments, "Повтор или отсутствие записи")
            assignments[key] = split
            subjects = {a["subject"] for a in labels[key]}
            require(len(subjects) == 1, "Неоднозначный участник")
            subject = subjects.pop()
            require(people.setdefault(subject, split) == split, "Пересечение участников между частями")
    require(len(labels) == len(assignments) == 190 and Counter(assignments.values()) ==
            {"train":133, "val":19, "test":38}, "Изменился состав частей")
    return labels, assignments


def index(offline, archive):
    def directory(name, end):
        path = REAL / ("" if name == "zip_tail" else "catalogs") / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            if archive:
                with archive.open("rb") as f:
                    f.seek(end-65536)
                    path.write_bytes(f.read(65536))
            elif not offline:
                grab(URL, path, end-65536, end, SIZE)
        require(sha256(path) == EXPECTED[name], "Изменился каталог Le2i")
        return path.read_bytes()

    table, catalogues = {}, {}
    with zipfile.ZipFile(ZipWindow(directory("zip_tail", SIZE), size=SIZE)) as outer:
        (REAL/"README.txt").write_bytes(outer.read("README.txt"))
        archives = outer.infolist()
        for member, nxt in zip(archives, archives[1:]):
            require(member.filename in EXPECTED and member.compress_type == zipfile.ZIP_STORED
                    and member.flag_bits == 8, "Структура ZIP Le2i не совпала")
            # В конце записи находится ZIP data descriptor длиной 16 байт.
            stop = nxt.header_offset-16
            start = stop-member.file_size
            require(start == member.header_offset + 30 + len(member.filename), "Ошибка смещения ZIP")
            tail = directory(member.filename, stop)
            name = member.filename[:-4]
            catalogues[name] = (tail, member.file_size, start)
            with zipfile.ZipFile(ZipWindow(tail, size=member.file_size)) as inner:
                infos = sorted(inner.infolist(), key=lambda e: e.header_offset)
                for i, info in enumerate(infos):
                    if not info.filename.lower().endswith(".avi"):
                        continue
                    match = re.search(r"/video \((\d+)\)\.avi$", info.filename, flags=re.I)
                    require(match, "Неожиданное имя AVI")
                    key = f"{name}/video_{match[1]}"
                    end = infos[i+1].header_offset if i+1 < len(infos) else inner.start_dir
                    require(key not in table and info.header_offset < end <= member.file_size, "Повтор пути")
                    table[key] = dict(scene=name, member=info.filename, start_byte=start+info.header_offset,
                                      end_byte_exclusive=start+end, avi_size=info.file_size, crc32=info.CRC)
    return table, catalogues


def descriptor(key, labels, split="test"):
    segments = sorted([(int(r["label"]), round(float(r["start"])*1000), round(float(r["end"])*1000))
                       for r in labels], key=lambda x:x[1])
    require(all(b > a >= 0 for code,a,b in segments), "Неверные границы сегментов")
    transitions = [s for s in segments if s[0] == 1]
    require(len(transitions) <= 1, "Проверьте несколько событий")
    name = "le2i-" + key.replace("/", "-")
    row = base("Le2i", name, "le2i-P"+labels[0]["subject"], REAL/split/(name+".avi"), split,
               "fall" if transitions else "no_transition", int(bool(transitions)), "", "PTS AVI")
    row.update(origin=PAGE, version="10.25666/DATAUBFC-2024-04-09 + OmniFall "+HF_COMMIT,
               license="CC BY-NC-SA 3.0 (видео), CC BY-NC-SA 4.0 (сегменты)",
               segments=json.dumps(segments, separators=(",",":")), segment_end_ms=max(t[2] for t in segments))
    if transitions:
        row.update(fall_start_ms=transitions[0][1], fall_end_ms=transitions[0][2])
    return row


def crc32(path):
    value = 0
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024**2), b""):
            value = zlib.crc32(block, value)
    return value


def mark_duplicates(done):
    """Дедупликация по байтам из AVI, без выбора по качеству действия или распознавания."""
    duplicates = {}
    for k in sorted(done, key=lambda x:(x.split("/")[0],int(x.rsplit("_",1)[1]))):
        r = done[k]
        first = duplicates.setdefault(r["digest"], k)
        require((r["split"],r["truth"]) == (done[first]["split"],done[first]["truth"]),
                "Один и тот же AVI имеет разные роли или классы")
        r["excluded"] = "" if first==k else "Копия SHA-256 "+first


def prepare(offline=False, workers=2, archive=None, part="test"):
    from research.external_download import ROOT
    require(part in ("train","val","test"),"Неизвестная часть")
    listing = TEST_LIST if part=="test" else LOG/f"le2i_{part}.csv"
    for path in (LOG, REAL/part, REAL/"temporary"):
        path.mkdir(parents=True, exist_ok=True)
    if archive:
        require(archive.stat().st_size == SIZE, "Требуется исходный FallDataset.zip")
    begin = time.perf_counter()
    labels, parts = partitions(offline)
    table, catalogs = index(offline, archive)
    require(set(table) == set(parts), "Набор меток не совпал с архивом")
    seen = defaultdict(list)
    for k,item in table.items():
        seen[(item["crc32"],item["avi_size"])].append(k)
    repeated = [v for v in seen.values() if len(v)>1]
    require(not any(parts[x]=="test" for group in repeated for x in group), "Копия контрольной записи")
    if not (LOG/"le2i_plan.csv").exists():
        save_csv(LOG/"le2i_plan.csv", [dict(key=k,split=parts[k],subject=labels[k][0]["subject"], **v)
                                        for k,v in sorted(table.items())])
    if not (LOG/"le2i_crc_repeats.json").exists():
        (LOG/"le2i_crc_repeats.json").write_text(json.dumps(repeated,indent=2),"utf8")
    selection = sorted(k for k in parts if parts[k]==part)
    print(part,len(selection),"AVI",sum(table[k]["avi_size"] for k in selection),"байт",flush=True)

    def one(key):
        item = table[key]
        row = descriptor(key, labels[key], part)
        target = ROOT / row["path"]
        if not target.is_file() or target.stat().st_size != item["avi_size"] or crc32(target) != item["crc32"]:
            start, end = item["start_byte"], item["end_byte_exclusive"]
            reserve(item["avi_size"] + end-start)
            tail, total, origin = catalogs[item["scene"]]
            block = REAL/"temporary"/(row["sequence"]+".bin")
            if archive:
                with archive.open("rb") as f:
                    f.seek(start)
                    content = f.read(end-start)
            else:
                if not offline:
                    grab(URL,block,start,end,SIZE)
                content = block.read_bytes()
            window = ZipWindow(tail,content,start-origin,total)
            tmp = target.with_suffix(".avi.tmp")
            with zipfile.ZipFile(window) as nested, nested.open(item["member"]) as src, tmp.open("wb") as out:
                shutil.copyfileobj(src,out,length=1024**2)
            require(tmp.stat().st_size == item["avi_size"] and crc32(tmp) == item["crc32"], "Неверный CRC AVI")
            tmp.replace(target)
            if not archive:
                block.unlink()
        # Никакого просмотра, детекции позы или отбора в зависимости от качества.
        ticks = []
        shape = None
        for _,ms,image in frames(row):
            require(shape is None or shape==image.shape, "Смена разрешения")
            shape = image.shape
            ticks.append(ms)
        require(len(ticks)>1 and ticks[0]==0, "Проверьте начало времени AVI")
        fps = (len(ticks)-1)*1000/ticks[-1]
        duration = round(len(ticks)*1000/fps)
        row.update(frames=len(ticks), timed_frames=len(ticks), fps=round(fps,4), end_ms=ticks[-1],
                   duration_ms=duration, resolution=f"{shape[1]}×{shape[0]}",
                   offset_ms=row["segment_end_ms"]-duration, status="decoded", digest=sha256(target))
        return row
    done, failed = {}, []
    # Порядок обхода фиксирован до загрузки, без отбора по результату.
    ordered = selection[::2]+selection[1::2]
    with ThreadPoolExecutor(workers) as pool:
        tasks = {pool.submit(one,k): k for k in ordered}
        for job in as_completed(tasks):
            key = tasks[job]
            try:
                done[key] = job.result()
            except Exception as exc:
                failed.append(key)
                print("Ошибка",key,type(exc).__name__,str(exc).split("?")[0][:100],flush=True)
            if done:
                mark_duplicates(done)
                checkpoint([done[k] for k in selection if k in done], listing, len(selection), begin, failed)
    require(not failed,"Требуется повтор получения Le2i")
    if part=="test":
        rows = test()
    else:
        from research.expand import real_train, real_val
        rows = real_train() if part=="train" else real_val()
    print("Состав Le2i", Counter(r["truth"] for r in rows))
