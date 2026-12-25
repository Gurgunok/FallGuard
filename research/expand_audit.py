"""Повторная проверка UE4 и технический контроль AVI Le2i без запуска распознавания."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import json
import os
import time
from collections import Counter, defaultdict

if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"

import cv2
import numpy as np

from research import expand
from research import expand_avi
from arguments import Parser
from research.external import read_csv, save_csv
from research.external_download import ROOT, require, sha256

LOG = expand.LOG


def dump(name, obj):
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    (LOG / name).write_text(text + "\n", encoding="utf-8")
    print(text, flush=True)


def describe(paths):
    """Девять равномерных отсчётов внешнего вида и восемь разностей соседних отсчётов."""
    gray, large = [], []
    for pos in np.linspace(0, len(paths)-1, 9).round().astype(int):
        image = cv2.imdecode(np.fromfile(paths[pos], np.uint8), cv2.IMREAD_COLOR)
        for arrays, shape in ((gray, (16,16)), (large, (128,96))):
            small = cv2.resize(image, shape, interpolation=cv2.INTER_AREA)
            arrays.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
    delta = np.diff(np.asarray(large, dtype=np.float32), axis=0).ravel()
    return np.asarray(gray, dtype=np.int16), delta/max(np.linalg.norm(delta), 1e-8)


def pairs(rows, descriptors):
    light = np.stack([d[0] for d in descriptors])
    velocities = np.stack([d[1] for d in descriptors])
    for i in range(1,len(rows)):
        errors = np.abs(light[:i]-light[i]).mean(axis=(1,2,3))
        for j in np.flatnonzero(errors <= 3):
            sim = float(np.dot(velocities[i], velocities[j]))
            yield dict(first=rows[j]["sequence"], second=rows[i]["sequence"],
                       mae=round(float(errors[j]),6), motion=round(sim,7),
                       probable_duplicate=int(errors[j] == 0 or sim >= .99))


def audit_ue4():
    rows = expand.ue4()
    keys = expand.plan()
    require(len({k[1] for k in keys}) == 200 and all(k[2] == 1 for k in keys), "Повтор анимаций")
    descriptions = []
    exact = defaultdict(list)
    for row in rows:
        files = sorted((ROOT / row["path"]).glob("*.png"), key=lambda f:int(f.stem.split("_")[2]))
        require(len(files) == int(row["frames"]), "Не все кадры доступны")
        descriptions.append(describe(files))
        exact[row["digest"]].append(row["sequence"])
    similar = list(pairs(rows, descriptions))
    if similar:
        save_csv(LOG/"ue4_similar.csv", similar)
    match = [r for r in similar if r["probable_duplicate"]]
    archive = LOG/"ue4_plan.csv"
    plan = read_csv(archive)
    require([r["sequence"] for r in rows] == [r["sequence"] for r in plan], "Отличается выборка")
    stats = dict(строк=len(rows), сохранено_V3=sum(int(r["pilot"]) for r in rows),
                 по_классам=Counter(r["label"] for r in rows),
                 по_истине=Counter(r["truth"] for r in rows),
                 новые_байты=sum(int(r["rgb_bytes"]) for r in plan if r["previous"]=="0"),
                 новых_кадров=sum(int(r["frames"]) for r in rows if r["pilot"]=="0"),
                 всего_кадров=sum(int(r["frames"]) for r in rows),
                 разрешения=Counter(r["resolution"] for r in rows),
                 разных_групп=len({r["group"] for r in rows}),
                 разных_номеров=len({k[1] for k in keys}),
                 разных_подписей=len(exact), сравнений=len(rows)*(len(rows)-1)//2,
                 близкий_фон=len(similar), возможные_повторы=match,
                 sha256_плана=sha256(archive), sha256_выборки=sha256(expand.UE_LIST))
    dump("ue4_verified.json", stats)
    require(len(exact) == len(rows), "Есть точные повторы")
    exclusions()


def exclusions():
    """Проверенные отсеивания до обучения. Исходные манифесты остаются доступны."""
    audit = json.loads((LOG/"ue4_verified.json").read_text("utf8"))
    known = {r["sequence"]:r for r in expand.ue4()}
    omit = {}
    for pair in audit["возможные_повторы"]:
        a, b = sorted([pair["first"],pair["second"]],
                      key=lambda seq: (-int(known[seq]["pilot"]), seq))
        require(known[a]["truth"]==known[b]["truth"], "Сходные анимации имеют разные классы")
        omit[b] = (f"Вероятная копия {a}, сходство изменений {pair['motion']:.7f}. "
                   "Сохранён исходный пилот либо меньший номер")
    for split in ("train","val"):
        manifest = LOG/f"le2i_{split}.csv"
        if manifest.exists():
            for r in read_csv(manifest):
                if r["excluded"]:
                    omit[r["sequence"]] = r["excluded"]
    if omit:
        save_csv(LOG/"exclusions.csv",[dict(sequence=k, reason=v) for k,v in sorted(omit.items())])
    return omit


def audit_test():
    """Декодирование на ЦП, сравнение числа кадров и PTS. Изображения не сохраняются."""
    rows = expand.test()
    checked = []
    for r in rows:
        path = ROOT/r["path"]
        require(sha256(path) == r["digest"], "Изменился исходный AVI")
        is_dib = expand_avi.is_dib(path)
        reference = expand_avi.frames(path) if is_dib else None
        n = 0
        for i, t, bgr in expand.frames(r):
            require(t >= 0 and bgr.ndim == 3 and bgr.shape[2] == 3, "Ошибка AVI")
            if reference is not None:
                num, ref_t, ref_bgr = next(reference)
                require(i == num and t == ref_t and np.array_equal(bgr, ref_bgr),
                        "Расхождение PyAV и DIB")
            n = i
        require(reference is None or next(reference,None) is None, "Лишние кадры в DIB")
        require(n == int(r["frames"]) and t == int(r["end_ms"]), "Неполный контейнер")
        if r["truth"] == "1":
            require(0 <= int(r["fall_start_ms"]) < int(r["fall_end_ms"]) <= int(r["duration_ms"]),
                    "Граница события за пределами видео")
        checked.append(dict(sequence=r["sequence"], participant=r["group"], frames=n, pts_end_ms=t,
                            duration_ms=r["duration_ms"], segment_end_ms=r["segment_end_ms"],
                            offset_ms=r["offset_ms"], pyav_dib="совпали" if is_dib else "другой формат"))
        print(r["sequence"], n, "кадров", flush=True)
    save_csv(LOG/"le2i_timing.csv", checked)
    labels = Counter((r["group"],r["truth"]) for r in rows)
    duration = sum(int(r["duration_ms"]) for r in rows)
    dump("le2i_verified.json", dict(всего=len(rows), по_классам=Counter(r["truth"] for r in rows),
                группы={f"{k[0]} класс {k[1]}":v for k,v in sorted(labels.items())},
                длительность_мс=duration, кадров=sum(int(r["frames"]) for r in rows),
                частота=Counter(r["fps"] for r in rows), разрешение=Counter(r["resolution"] for r in rows),
                сверка=Counter(r["pyav_dib"] for r in checked),
                макс_разность_мс=max(abs(int(r["offset_ms"])) for r in rows),
                sha256_списка=sha256(expand.TEST_LIST)))


def summarize():
    """Сводка и контроль границ между всеми частями, включая исходные дубли."""
    ue = expand.ue4()
    omit = exclusions()
    included = expand.real_train()+expand.real_val()+expand.test()
    raw = []
    for path in (LOG/"le2i_train.csv", LOG/"le2i_val.csv", expand.TEST_LIST):
        raw.extend(read_csv(path))
    require(len(raw) == len({r["sequence"] for r in raw}) == 190, "Неполный список Le2i")
    require(len({r["digest"] for r in raw}) == len(included), "Неучтённые дубли")
    groups, digests = defaultdict(set), defaultdict(set)
    duplicates = defaultdict(list)
    for r in raw:
        groups[r["group"]].add(r["split"])
        digests[r["digest"]].add(r["split"])
        duplicates[r["digest"]].append(r["sequence"])
        events = [s for s in json.loads(r["segments"]) if s[0] == 1]
        require(len(events) == int(r["truth"]), "Расхождение метки и сегмента")
        for _,start,end in events:
            require(0 <= start < end <= int(r["duration_ms"]), "Событие за границей ролика")
    require(all(len(s) == 1 for s in list(groups.values())+list(digests.values())),
            "Пересечение участников или записей")
    for r in ue:
        r.update(segment_end_ms="", offset_ms="", excluded=omit.get(r["sequence"], ""))
    save_csv(LOG/"manifest.csv",ue+raw)
    stats = []
    for part in ("ue4", "train", "val", "test"):
        source = ue if part=="ue4" else [r for r in raw if r["split"]==part]
        work = [r for r in source if not r["excluded"]]
        stats.append(dict(source=source[0]["source"],split=source[0]["split"],total=len(source),
                          excluded=len(source)-len(work),included=len(work),
                          positive=sum(r["truth"]=="1" for r in work),
                          negative=sum(r["truth"]=="0" for r in work),
                          groups=len({r["group"] for r in work}),
                          frames=sum(int(r["frames"]) for r in work),
                          duration_ms=sum(int(r["duration_ms"]) for r in work),
                          max_absolute_end_offset_ms=max(abs(int(r["offset_ms"] or 0)) for r in work)))
    save_csv(LOG/"counts.csv",stats)
    dump("summary.json",dict(выборки=stats,повторы=[v for v in duplicates.values() if len(v)>1],
            пересечений_по_участникам=0,пересечений_по_контрольной_сумме=0,
            sha256_манифеста=sha256(LOG/"manifest.csv")))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    cv2.setNumThreads(1)
    p = Parser(description=__doc__)
    p.add_argument("source", choices=("ue4","le2i","summary","exclusions"), help="источник записей или сводка")
    args = p.parse_args()
    start = time.perf_counter()
    if args.source == "ue4":
        audit_ue4()
    elif args.source=="le2i":
        audit_test()
    elif args.source=="exclusions":
        print("Исключено",len(exclusions()))
    else:
        summarize()
    print("Время проверки, с", round(time.perf_counter()-start,2))
