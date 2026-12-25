"""Подготовка UE4 и изолированной внешней проверки для FallGuard V4."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import json
import shutil
import threading
import time
import zipfile
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from research import external
from research.external_download import (CLASSES, ROOT, UE, UE_SIZE, UE_ZIP, ZipWindow, drive_link,
                               grab, require, ue_catalog, ue_index, ue_name, ue_selection)
from arguments import Parser

LOG = ROOT / "evidence/v4/datasets"
UE_DIR = UE / "v4"
REAL = ROOT / "data_external/Le2i"
RESERVE = 16 * 1024**3
UE_LIST = LOG / "ue4.csv"
TEST_LIST = LOG / "le2i.csv"
MSK = timezone(timedelta(hours=3))


def reserve(size=0):
    free = shutil.disk_usage(ROOT).free
    require(free >= RESERVE + size + 1024**3, "Сохраняется запас свободного места 16 ГиБ")
    return free


def plan():
    """Состав первых 40 совпадает с V3. Дальше пары чередуются по классам."""
    initial = ue_selection()
    extra = [key[1] for key in ue_selection(100)[40:]]
    for i in range(80):
        initial.append((CLASSES[i % 3], extra[i], 1))
        initial.append((CLASSES[3 + i % 2], extra[80+i], 1))
    return initial


def frames(row):
    """Единый интерфейс (номер, время в мс, BGR), без меток действий на входе модели."""
    if row["source"] == "UE4":
        yield from external.frames(row)
        return
    path = (ROOT / row["path"]).resolve()
    require(row["source"] == "Le2i" and path.is_relative_to(REAL.resolve()), "Неизвестный источник")
    # OpenCV 5.1.0 в Windows аварийно завершался на DIB 24.
    # Читается только видеопоток, с собственными PTS исходного AVI.
    import av
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        previous = -1
        count = 0
        for picture in video.decode(video=0):
            require(picture.pts is not None and picture.time_base is not None, "В AVI нет PTS")
            ms = round(1000*picture.pts*picture.time_base)
            require(ms > previous, "Немонотонный PTS")
            count += 1
            yield count, ms, picture.to_ndarray(format="bgr24")
            previous = ms
        require(count > 0 and count == stream.frames, "Неполное декодирование AVI")


def ue4(limit=200):
    """Проверенные записи обучения. limit позволяет заранее взять готовый префикс."""
    require(40 <= limit <= 200, "Диапазон от 40 до 200")
    records = external.read_csv(UE_LIST)
    by_id = {r["sequence"]: r for r in records}
    keys = [ue_name(k) for k in plan()[:limit]]
    require(all(i in by_id for i in keys), "Подготовка блока UE4 не завершена")
    rows = [by_id[i] for i in keys]
    require(len({r["group"] for r in rows}) == len({r["digest"] for r in rows}) == limit and
            all(r["source"] == "UE4" and r["split"] == "train" and r["status"] == "decoded"
                and not r["excluded"] for r in rows), "Ошибка состава обучающей части")
    return rows


def test():
    """Официальный внешний тест. Не подключается к обучению и выбору параметров."""
    records = external.read_csv(TEST_LIST)
    require(len(records) == len({r["sequence"] for r in records}) == 38, "Неполный тест Le2i")
    require({r["group"] for r in records} == {"le2i-P2", "le2i-P7"}
            and all(r["source"] == "Le2i" and r["split"] == "test" and r["status"] == "decoded"
                    and not r["excluded"] for r in records), "Нарушена изоляция теста")
    require(len({r["digest"] for r in records}) == 38, "В тестовой части есть повтор")
    from research.expand_real import partitions
    labels, parts = partitions(True)
    reference = {"le2i-"+k.replace("/", "-"): "le2i-P"+labels[k][0]["subject"]
                 for k in parts if parts[k]=="test"}
    require(reference == {r["sequence"]:r["group"] for r in records},
            "Состав отличается от списка OmniFall cs test")
    return records


def _real_partition(part, partial=False):
    """Группы и исходный список повторно сверяются с неизменяемым cs-разбиением."""
    from research.expand_real import partitions
    require(part in ("train", "val"), "В тестовую часть переходить запрещено")
    labels, parts = partitions(True)
    rows = external.read_csv(LOG/f"le2i_{part}.csv")
    expected = {"le2i-"+k.replace("/", "-"):"le2i-P"+labels[k][0]["subject"]
                for k, s in parts.items() if s==part}
    require(len(rows) == len({r["sequence"] for r in rows}) and
            all(r["source"] == "Le2i" and r["split"] == part and r["status"] == "decoded" and
                expected.get(r["sequence"]) == r["group"] for r in rows), "Ошибка изоляции Le2i")
    if not partial:
        require(len(rows) == len(expected), "Часть Le2i ещё загружается")
    result = [r for r in rows if not r["excluded"]]
    require(len(result)==len({r["digest"] for r in result}), "В рабочем списке повторяется запись")
    return result


def real_train(partial=False):
    return _real_partition("train", partial)


def real_val(partial=False):
    return _real_partition("val", partial)


def checkpoint(rows, target, total, start, failed):
    if target.exists() and len(rows)<total and len(external.read_csv(target))>len(rows):
        # Повторный запуск не должен подменять уже готовый манифест неполной таблицей.
        return
    external.save_csv(target,rows)
    elapsed = time.perf_counter()-start
    count = len(rows)
    progress = dict(время_МСК=datetime.now(MSK).isoformat(timespec="seconds"),
                    всего=total, готово=count, ошибок=len(failed), повторить=failed,
                    кадров=sum(int(r["frames"]) for r in rows), секунд=round(elapsed, 2),
                    оценка_остатка_с=round((total-count)*elapsed/count, 1),
                    свободно_ГиБ=round(shutil.disk_usage(ROOT).free/1024**3, 2))
    target.with_suffix(".json").write_text(json.dumps(progress, ensure_ascii=False, indent=2), "utf8")
    print(target.stem, f"{count}/{total}", "ошибок", len(failed), "с", round(elapsed, 2), flush=True)


def ue_prepare(offline=False, workers=4, archive=None):
    LOG.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    keys = plan()
    require(len({n for c,n,v in keys}) == 200 and {v for c,n,v in keys} == {1}, "Повтор анимации")
    previous_ids = {ue_name(k) for k in keys[:40]}
    previous = {}
    if external.PILOT.is_file():
        previous = {r["sequence"]: r for r in external.pilot() if r["source"] == "UE4"}
        require(previous_ids == set(previous), "Нарушен состав пилота V3")
    local = archive or UE_ZIP
    if offline:
        require(local.is_file() or (UE/"directory.zip").is_file(), "Нет локального каталога UE4")
    directory = ue_catalog(local)
    window = None if directory == local else ZipWindow(directory.read_bytes())
    with zipfile.ZipFile(window or directory) as z:
        groups, stops = ue_index(z)
        lock = threading.Lock()
        refs = []
        for k in keys:
            files = groups[k]
            require(sorted(i for i, t, e in files) == list(range(1, len(files)+1)), "Разрыв индексов")
            start = files[0][2].header_offset
            stop = stops[files[-1][2].filename]
            require(0 < stop - start < 200*1024**2, "Слишком большой диапазон")
            refs.append(dict(sequence=ue_name(k), action=k[0], animation=k[1], camera=k[2],
                             frames=len(files), start_byte=start, end_byte_exclusive=stop,
                             rgb_bytes=sum(e.file_size for _, _, e in files),
                             previous=int(ue_name(k) in previous_ids)))
        external.save_csv(LOG/"ue4_plan.csv", refs)
        print("План",len(refs),"кадров",sum(r["frames"] for r in refs),
              "новых байт",sum(r["rgb_bytes"] for r in refs[40:]), flush=True)
        url = drive_link() if window and not offline else None
        def process(k, ref):
            seq = ref["sequence"]
            original = UE/"frames"/seq
            use_original = seq in previous_ids and original.is_dir()
            out = original if use_original else UE_DIR/"frames"/seq
            files = groups[k]
            def valid(item):
                file = out/Path(item.filename).name
                return file.is_file() and file.stat().st_size == item.file_size and zlib.crc32(file.read_bytes()) == item.CRC
            need = [item for _,_,item in files if not valid(item)]
            if need:
                require(not use_original, "Повреждён исходный пилот V3. Перезапись исключена")
                out.mkdir(parents=True, exist_ok=True)
                reserve(ref["rgb_bytes"]*2)
                start = ref["start_byte"]
                if window:
                    packed = UE_DIR/"temporary"/(seq+".bin")
                    if not offline:
                        grab(url, packed, start, ref["end_byte_exclusive"], UE_SIZE)
                    block = packed.read_bytes()
                with lock:
                    if window:
                        window.chunks[1] = (start, block)
                    for item in need:
                        dest = out / Path(item.filename).name
                        temp = dest.with_suffix(".png.tmp")
                        temp.write_bytes(z.read(item))
                        temp.replace(dest)
                        require(valid(item), "Ошибка CRC после записи PNG")
                if window:
                    # Локальная одноразовая копия только что проверенных записей.
                    packed.unlink()
            row = external.ue_row(dict(sequence=seq, action=k[0], animation=str(k[1]), camera="1",
                                        frames=ref["frames"], pilot="1"))
            row.update(pilot=ref["previous"], path=out.relative_to(ROOT).as_posix())
            external.decode(row)
            if seq in previous:
                require(row["digest"] == previous[seq]["digest"], "Не совпала визуальная подпись пилота")
            return row
        ready, failed = {}, []
        with ThreadPoolExecutor(workers) as pool:
            pending = {pool.submit(process, k, ref): ref["sequence"] for k, ref in zip(keys,refs)}
            for job in as_completed(pending):
                seq = pending[job]
                try:
                    ready[seq] = job.result()
                except Exception as exc:
                    failed.append(seq)
                    print("Ошибка",seq,type(exc).__name__,str(exc).split("?")[0][:100], flush=True)
                if ready:
                    ordered = [ready[ue_name(k)] for k in keys if ue_name(k) in ready]
                    checkpoint(ordered, UE_LIST, len(keys), started, failed)
        require(not failed, "Повторите подготовку только для неполученных записей")
        rows = ue4()
        require(len({r["digest"] for r in rows}) == len(rows), "В UE4 есть одинаковые подписи")
        print("Состав UE4",Counter(r["label"] for r in rows))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = Parser(description=__doc__)
    p.add_argument("source", choices=("ue4","le2i"), help="источник записей")
    p.add_argument("--offline", action="store_true", help="проверка без сети")
    p.add_argument("--workers", type=int, default=4, choices=(1,2,3,4,5,6), help="число задач")
    p.add_argument("--part", choices=("train","val","test"),default="test",help="часть Le2i")
    p.add_argument("--archive", type=Path, help="импорт полного официального ZIP")
    args = p.parse_args()
    if args.archive:
        require(args.archive.is_file(), "Локальный ZIP не найден")
    if args.source == "ue4":
        ue_prepare(args.offline, args.workers, args.archive)
    else:
        from research.expand_real import prepare
        prepare(args.offline, args.workers, args.archive, args.part)


if __name__ == "__main__":
    main()
