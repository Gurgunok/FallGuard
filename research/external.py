"""Подготовка синтетических обучающих записей. Метки не передаются модели позы."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

import csv
import hashlib
import json
from collections import Counter

import cv2
import numpy as np

from research.external_download import ROOT, UE, OF, LOG, UE_VIEW, HF, HF_COMMIT, UE_SIZE, require, init
from research.external_pilot import metadata

MANIFEST = ROOT / "evidence/dataset_manifest.csv"
PILOT = LOG / "pilot.csv"


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as src:
        return list(csv.DictReader(src))


def save_csv(path, rows):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as dst:
        writer = csv.DictWriter(dst, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def pilot():
    """Возвращаются лишь полностью проверенные записи обучения из двух пилотных выборок."""
    rows = read_csv(PILOT)
    require(len(rows) == 80 and len({r["group"] for r in rows}) == 80, "Пилот неполон или есть повторы")
    require(all(r["split"] == "train" and r["status"] == "decoded" and not r["excluded"]
                for r in rows), "Пилот содержит посторонние записи")
    require(Counter((r["source"], r["truth"]) for r in rows) ==
            Counter({(s, y): 20 for s in ("UE4", "OmniFall") for y in ("0", "1")}),
            "Нарушена стратификация")
    return rows


def frames(row):
    """Выход (номер с 1, миллисекунды, BGR), без доступа к меткам действия."""
    source = row["source"]
    path = (ROOT / row["path"]).resolve()
    root = {"UE4": UE, "OmniFall": OF, "CAUCAFall": ROOT / "data_external/CAUCAFall"}[source]
    require(path.is_relative_to(root.resolve()), "Путь не относится к источнику")
    if source == "UE4" and path.is_dir():
        files = sorted(path.glob("*.png"), key=lambda f: int(f.stem.split("_")[2]))
        require(len(files) == int(row["frames"]), "Не совпало число PNG")
        for i, file in enumerate(files, 1):
            number = int(file.stem.split("_")[2])
            require(number == i, "Разрыв нумерации UE4")
            frame = cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)
            require(frame is not None, f"Нечитаемый PNG {file.name}")
            yield i, (number-1)*100, frame
        return
    require(path.is_file() and path.suffix.lower() in {".avi", ".mp4", ".mkv"}, "Нет файла видео")
    cap = cv2.VideoCapture(str(path))
    try:
        require(cap.isOpened(), "Не удалось открыть видео")
        total, previous, count = round(cap.get(cv2.CAP_PROP_FRAME_COUNT)), -1, 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            count += 1
            ms = round(cap.get(cv2.CAP_PROP_POS_MSEC))
            require(ms > previous, "Нарушен порядок PTS")
            yield count, ms, frame
            previous = ms
        require(count and count == total, "Неполное декодирование MP4")
    finally:
        cap.release()


def base(source, name, group, path, split, label, y, count, timestamps):
    ue = source == "UE4"
    return dict(sequence=name, source=source, version=f"ZIP64-{UE_SIZE}" if ue else HF_COMMIT,
                license="CC BY 4.0" if ue else "CC BY-NC 4.0 (видео), CC BY-NC-SA 4.0 (разметка)",
                origin=UE_VIEW if ue else HF+"data_files/omnifall-synthetic_av1.tar",
                path=path.relative_to(ROOT).as_posix() if path else "", group=group, split=split,
                label=label, truth=y, frames=count, timed_frames="", duration_ms="", end_ms="",
                timestamps=timestamps, fps="", resolution="", fall_start_ms="", fall_end_ms="",
                segments="", status="unprocessed", excluded="", digest="", pilot=0)


def ue_row(record):
    name = record["sequence"]
    category = record["action"]
    truth = int(category in ("Faint", "Slip", "Stumble"))
    group = "ue4-" + category.lower() + "-" + record["animation"]
    row = base("UE4", name, group, UE / "frames" / name, "train", category, truth,
               int(record["frames"]), "индекс PNG, 10 Гц по паспорту")
    row.update(fps=10, duration_ms=row["frames"]*100, end_ms=(row["frames"]-1)*100)
    if record["pilot"] == "1":
        row["pilot"] = 1
    else:
        row["excluded"] = "другой ракурс" if record["camera"] == "2" else "вне пилота"
    return row


def omni_row(name, segments, split, selected):
    seq = "of-" + Path(name).name
    codes = [int(s["label"]) for s in segments]
    times = [(int(s["label"]), round(float(s["start"])*1000), round(float(s["end"])*1000))
             for s in segments]
    if 1 in codes:
        label, y = "fall", 1
    elif 2 in codes:
        label, y = "fallen", ""
    elif 9 in codes:
        label, y = "unknown", ""
    else:
        activities = {5: "lie_down", 3: "sit_down", 7: "stand_up", 6: "lying", 10: "kneel_down",
                      11: "kneeling", 0: "walk", 4: "sitting", 8: "standing", 12: "squat_down",
                      13: "squatting", 14: "crawl", 15: "jump"}
        label, y = next((v for k, v in activities.items() if k in codes), "unknown"), 0
    row = base("OmniFall", seq, seq, OF / "video" / (name+".mp4"), split, label, y, "", "PTS MP4")
    row.update(segments=json.dumps(times, separators=(",", ":")), duration_ms=max(t[2] for t in times))
    if 1 in codes:
        _, start, end = times[codes.index(1)]
        row.update(fall_start_ms=start, fall_end_ms=end)
    if name in selected:
        require(split == "train" and y != "", "Попадание посторонних данных в обучение")
        row["pilot"] = 1
    else:
        row["excluded"] = "вне пилота" if split == "train" else "официальная отложенная часть"
    return row


def decode(row):
    signature = hashlib.sha256()
    samples = []
    ticks = []
    shape = None
    for i, t, bgr in frames(row):
        require(shape is None or shape == bgr.shape, "Смена размера кадра")
        shape = bgr.shape
        gray = cv2.cvtColor(cv2.resize(bgr, (16, 16), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        signature.update(gray.tobytes())
        samples.append(gray)
        ticks.append(t)
    require(len(ticks) > 1, "Недостаточно кадров")
    interval = round(float(np.median(np.diff(ticks))))
    fps = (len(ticks)-1)*1000/(ticks[-1]-ticks[0])
    duration = ticks[-1] + interval
    if row["source"] == "OmniFall":
        require(abs(duration-int(row["duration_ms"])) <= 2*interval,
                f"Разметка {row['duration_ms']} мс и видео {duration} мс расходятся")
    row.update(frames=len(ticks), timed_frames=len(ticks), end_ms=ticks[-1], duration_ms=duration,
               fps=round(fps, 3), resolution=f"{shape[1]}×{shape[0]}",
               status="decoded", digest=signature.hexdigest())
    return np.stack([samples[i] for i in np.linspace(0, len(samples)-1, 9).round().astype(int)])


def build():
    labels, parts = metadata()
    selected = {line.split("  ", 1)[1] for line in (LOG / "omni_pilot_sha256.txt").read_text("utf8").splitlines()}
    rows = [ue_row(record) for record in read_csv(LOG / "ue4_index.csv")]
    rows.extend(omni_row(k, labels[k], parts[k], selected) for k in sorted(parts))
    chosen = [r for r in rows if r["pilot"]]
    miniatures = []
    for row in chosen:
        try:
            miniature = decode(row)
            miniatures.append(miniature)
            print(row["sequence"], row["frames"], row["end_ms"], row["fps"], row["label"], flush=True)
        except Exception as exc:
            row.update(status="failed", excluded=str(exc))
            print("Ошибка", row["sequence"], str(exc), flush=True)
    save_csv(LOG / "decoding.csv", chosen)
    require(len(miniatures) == len(chosen) == 80, "Пилот не прошёл полную проверку")
    require(len({r["digest"] for r in chosen}) == len(chosen), "Точная копия внешней записи")
    small = np.array(miniatures, dtype=np.int16)
    for i in range(1, len(chosen)):
        errors = np.abs(small[:i] - small[i]).mean(axis=(1, 2, 3))
        # У разных анимаций UE4 повторяется интерьер, поэтому его яркость сама
        # по себе не доказывает совпадение действий. Отдельно проверяем движение.
        require(all(err > 3 or chosen[i]["source"] == chosen[j]["source"] == "UE4"
                    for j, err in enumerate(errors)), "Вероятная копия в разных источниках")
    save_csv(PILOT, chosen)
    pilot()
    return rows


if __name__ == "__main__":
    from arguments import Parser
    Parser(description=__doc__).parse_args()
    init()
    sys.stdout.reconfigure(encoding="utf-8")
    build()
