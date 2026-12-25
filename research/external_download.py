"""Официальные источники UE4 и OF-Synthetic. Скачивание без входа и без пользовательских токенов."""
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import research  # подключает общие модули из src

from arguments import Parser
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import tarfile
import csv
import hashlib
import io
import re
import shutil
import struct
import time
import zipfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
UE = ROOT / "data_external/UE4"
OF = ROOT / "data_external/OmniFall"
LOG = ROOT / "evidence/external"
UE_ID = "1c_UirWUuqJPMAohLENPUDOVuBbPIrArE"
DRIVE = "https://drive.usercontent.google.com/download"
UE_VIEW = "https://drive.google.com/file/d/" + UE_ID + "/view?usp=sharing"
UE_SITE = "https://github.com/carolinehuang033/UE4_Fall_Detection_Dataset"
UE_ZIP = UE / "UE4_Fall_Detection_Dataset.zip"
UE_SIZE = 58548787364
HF_ID = "simplexsigil2/omnifall"
HF_COMMIT = "83572a37b9e3081df8c06a56874b1d1f2a19386c"
HF = f"https://huggingface.co/datasets/{HF_ID}/resolve/{HF_COMMIT}/"
OF_TAR = OF / "data_files/omnifall-synthetic_av1.tar"
OF_SIZE = 9716480000
OF_SHA = "c1f7b3beeedf2ffbdb3a3c131da512ceef0d788a93aac93c656b3978a945f13a"
MIN_FREE = 10 * 1024**3
HASHES = {
    "labels/of-syn.csv": "c2b92c08a388fcd54e19fbe6236c38fc976c5c25701c44f178d9f30ca985ed7a",
    "labels/label2id.csv": "e5e2de05f00818378ad36b3b310f4c9fc28d2300bc80aa25599de7e9a4ca3b7e",
    "videos/metadata.csv": "f20592e15407050f04118f0f88ef977a43b287dd4eb5d518a1338707c3bda874",
    "data_files/syn_frame_wise_labels.tar.zst": "0f6025389eade4c047b56a92c37b3f34b43e380fe9214a421f9b50660ecc3113",
    "splits/syn/random/train.csv": "d7c53856c81c6c86524b280fd6cdf1f6f4c6b8a58e37ca0f8ea1abce36e3567b",
    "splits/syn/random/val.csv": "ed194f857f6dd2481657ee516ae6bb8a09531f9dee0a5b9272144285897dbe5f",
    "splits/syn/random/test.csv": "3b7a96450d613ffdb1ea7e3a7ab4c98e72ad7372a09d5af9709ec2f571638703",
    "labels/caucafall.csv": "7283def2b2aa80f4b6004ce59262114ef9e4dca22601f8f0afa37983d1286c9e",
    "splits/cs/caucafall/train.csv": "6bf6bb2a3613ba908a90f84c3f14e86902b4b025c1888620dabda02d1ee53a0f",
    "splits/cs/caucafall/val.csv": "4d6a321ca7b92ffd29a254ee4b97cee8bab31f17cfd52916b8aea7543a7ab63c",
    "splits/cs/caucafall/test.csv": "772f0c42bed6fca09295c7c4ee908799871072f6da3cc6ae6e5504dc577d2323",
}


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def capacity(size):
    require(shutil.disk_usage(ROOT).free - size >= MIN_FREE, "Недостаточно места с учётом резерва 10 ГиБ")


def sha256(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def init():
    for path in (UE, OF, LOG):
        path.mkdir(parents=True, exist_ok=True)


def annotation(fn, offline=False):
    dest = OF / fn
    expected = HASHES[fn]
    if not dest.is_file() or sha256(dest) != expected:
        require(not offline, f"Нужна исходная таблица {fn}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urlopen(HF + fn, timeout=60) as response:
            tmp.write_bytes(response.read())
        require(sha256(tmp) == expected, f"Изменились опубликованные данные {fn}")
        tmp.replace(dest)
    return dest


def drive_link():
    query = {"id": UE_ID, "export": "download"}
    with urlopen(DRIVE + "?" + urlencode(query), timeout=30) as resp:
        if "text/html" not in resp.headers.get("Content-Type", ""):
            return DRIVE + "?" + urlencode(query)
        body = resp.read(12000).decode()
    # Штатная форма для файла, размер которого превышает лимит сканера Drive.
    params = dict(re.findall('name="([^"]*)" value="([^"]*)"', body))
    require("scan this file for viruses" in body and params.get("id") == UE_ID
            and params.keys() == {"id", "export", "confirm", "uuid"},
            "Получение ZIP недоступно. Проверьте страницу файла Google Drive вручную")
    return DRIVE + "?" + urlencode(params)


def grab(url, path, start, end, size):
    """Запрос частей вдоль одного непрерывного диапазона. Проверяется Content-Range."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size == end - start:
        return path
    temp = path.with_suffix(path.suffix + ".part")
    retries = 0
    while True:
        offset = start + (temp.stat().st_size if temp.exists() else 0)
        if offset == end:
            break
        require(offset < end, "Неполная копия длиннее исходника")
        stop = min(end, offset + 128 * 1024**2)
        capacity(stop - offset)
        try:
            request = Request(url, headers={"Range": f"bytes={offset}-{stop - 1}"})
            with urlopen(request, timeout=100) as response:
                require(response.status == 206 and
                        response.headers.get("Content-Range") == f"bytes {offset}-{stop - 1}/{size}",
                        "Сервер не подтвердил запрошенный диапазон")
                with temp.open("ab") as f:
                    shutil.copyfileobj(response, f, length=512 * 1024)
            require(temp.stat().st_size == stop-start, "Неполный ответ сервера")
            retries = 0
            print(f"{path.name} {stop-start}/{end-start}", flush=True)
        except Exception as exc:
            retries += 1
            print(f"{path.name} ошибка {type(exc).__name__} {getattr(exc, 'code', '')}", flush=True)
            if retries > 5:
                raise RuntimeError(f"Не удалось получить {path.name}") from None
            time.sleep(2**retries)
    temp.replace(path)
    return path


def ue_catalog(local=UE_ZIP):
    if local.exists():
        require(local.stat().st_size == UE_SIZE, "Ожидается исходный ZIP64 UE4")
        with local.open("rb") as f:
            f.seek(-25274624, 2)
            require(hashlib.sha256(f.read()).hexdigest() == "919c94127fb7b065cefcf8157dc49554e1ff4ca2be03f684714d1ba75a33f518",
                    "Архив не совпадает с опубликованным каталогом UE4")
        return local
    path = UE / "directory.zip"
    if not path.exists():
        url = drive_link()
        tail = grab(url, UE / "zip_tail", UE_SIZE-65536, UE_SIZE, UE_SIZE).read_bytes()
        pos = tail.rfind(b"PK\x06\x06")
        require(pos >= 0, "Нет записи ZIP64")
        *_, length, start = struct.unpack_from("<4sQHHIIQQQQ", tail, pos)
        require(length < 100*1024**2 and start + length + 98 == UE_SIZE, "Изменилась структура ZIP")
        grab(url, path, start, UE_SIZE, UE_SIZE)
    require(sha256(path) == "919c94127fb7b065cefcf8157dc49554e1ff4ca2be03f684714d1ba75a33f518",
            "Изменился каталог UE4")
    return path


class ZipWindow(io.RawIOBase):
    """Файловый интерфейс ZIP64 из локального каталога и одного диапазона данных."""
    def __init__(self, directory, block=b"", offset=0, size=UE_SIZE):
        self.size = size
        self.chunks = [(size-len(directory), directory), (offset, block)]
        self.pos = 0

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        self.pos = (0, self.pos, self.size)[whence] + offset
        return self.pos

    def tell(self):
        return self.pos

    def read(self, size=-1):
        if self.pos >= self.size:
            return b""
        for start, data in self.chunks:
            i = self.pos - start
            if 0 <= i < len(data):
                result = data[i:] if size < 0 else data[i:i+size]
                self.pos += len(result)
                return result
        raise ValueError(f"Нет диапазона ZIP со смещения {self.pos}")


CLASSES = ("Faint", "Slip", "Stumble", "kneel", "Sleep")


def ue_index(z):
    groups = defaultdict(list)
    entries = sorted(z.infolist(), key=lambda e: e.header_offset)
    stops = {a.filename: b.header_offset for a, b in zip(entries, entries[1:])}
    for item in entries:
        found = re.fullmatch(r".*/(Faint|Slip|Stumble|kneel|Sleep)/Images/([12])_(\d+)_(\d+)_(Task\w*)\.png", item.filename)
        if found:
            category, cam, action, frame, task = found.groups()
            groups[(category, int(action), int(cam))].append((int(frame), task, item))
    require(len(groups) == 2000 and sum(map(len, groups.values())) == 141351,
            "Структура каталога UE4 отличается от проверенной версии")
    return groups, stops


def ue_selection(count=20):
    """По одному ракурсу. Номера сцен не повторяются между классами пилота."""
    require(1 <= count <= 100, "Укажите от 1 до 100 примеров каждого класса")
    candidates = sorted(range(1, 201), key=lambda n: hashlib.sha256(f"FallGuard-2026-{n}".encode()).digest())
    return [(CLASSES[i % 3] if i < count else CLASSES[3 + (i-count) % 2], n, 1)
            for i, n in enumerate(candidates[:count*2])]


def ue_name(key):
    c, n, cam = key
    return f"ue4-{c.lower()}-{n:03d}-c{cam}"


def ue_download(count=20, local=UE_ZIP, offline=False, workers=3):
    if offline:
        require(local.exists() or (UE / "directory.zip").exists(), "Нет ZIP или каталога UE4")
    directory = ue_catalog(local)
    window = None if directory == local else ZipWindow(directory.read_bytes())
    lock = threading.Lock()
    with zipfile.ZipFile(window or directory) as z:
        groups, stops = ue_index(z)
        keys = ue_selection(count)
        with (LOG / "ue4_index.csv").open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(["sequence", "action", "animation", "camera", "frames", "pilot", "crc_chain"])
            for key, group in sorted(groups.items()):
                crcs = b"".join(struct.pack("<I", item.CRC) for i, task, item in sorted(group))
                writer.writerow([ue_name(key), *key, len(group), int(key in keys), hashlib.sha256(crcs).hexdigest()])
        url = drive_link() if window and not offline else None
        if window:
            license_file = UE / "license_block"
            if not offline:
                grab(url, license_file, 0, 30000, UE_SIZE)
            window.chunks[1] = (0, license_file.read_bytes())
        license_bytes = z.read("UE4_Fall_Detection_Dataset/LICENSE.txt")
        require(b"CC BY 4.0" in license_bytes, "Проверьте лицензию в обновлённом архиве")
        (UE / "LICENSE.txt").write_bytes(license_bytes)

        def process(key):
            seq = ue_name(key)
            frames = groups[key]
            require(sorted(i for i, t, e in frames) == list(range(1, len(frames)+1)), f"Пропуск в {seq}")
            out = UE / "frames" / seq
            out.mkdir(exist_ok=True, parents=True)
            def file_of(item):
                return out / Path(item.filename).name
            import zlib
            def valid(item):
                f = file_of(item)
                return f.exists() and f.stat().st_size == item.file_size and zlib.crc32(f.read_bytes()) == item.CRC
            if all(valid(item) for _, _, item in frames):
                print(seq, "кэш", len(frames), flush=True)
                return
            if window:
                start = frames[0][2].header_offset
                end = stops[frames[-1][2].filename]
                require(0 < end-start < 200*1024**2, "Непредвиденная структура ZIP")
                block = UE / "ranges" / f"{seq}.bin"
                if not offline:
                    grab(url, block, start, end, UE_SIZE)
                chunk = block.read_bytes()
            with lock:
                if window:
                    window.chunks[1] = (start, chunk)
                for _, _, item in frames:
                    if valid(item):
                        continue
                    raw = z.read(item)
                    dest = file_of(item)
                    dest.write_bytes(raw)
                    require(valid(item), f"Ошибка записи {seq}")
            print(seq, "CRC подтверждён", len(frames), flush=True)

        failures = []
        with ThreadPoolExecutor(workers) as pool:
            tasks = {pool.submit(process, key): key for key in keys}
            for task in as_completed(tasks):
                try:
                    task.result()
                except Exception as exc:
                    failures.append(ue_name(tasks[task]))
                    print("Ошибка", failures[-1], type(exc).__name__, str(exc).split("?")[0][:100], flush=True)
        require(not failures, f"Нужна повторная загрузка {failures}")


def omni_download():
    capacity(max(0, OF_SIZE - max((f.stat().st_size for f in OF_TAR.parent.glob(OF_TAR.name + "*")), default=0)))
    grab(HF + OF_TAR.relative_to(OF).as_posix(), OF_TAR, 0, OF_SIZE, OF_SIZE)
    require(sha256(OF_TAR) == OF_SHA, "Контрольная сумма TAR не совпала с опубликованной")
    print("Контрольная сумма TAR подтверждена", flush=True)


def inventory(archive, extract=False):
    from research.external_pilot import metadata
    labels, parts = metadata()
    seen = set()
    counts = Counter()
    rows = []
    with tarfile.open(archive, "r:") as tar:
        for info in tar:
            if not info.isfile() or not info.name.endswith(".mp4"):
                continue
            name = info.name.removeprefix("./").removesuffix(".mp4")
            require(name in parts and name not in seen and re.fullmatch(r"[a-z_]+/[a-z_0-9]+", name),
                    "Повтор или неизвестный файл в TAR")
            seen.add(name)
            split = parts[name]
            counts[split] += 1
            checksum = ""
            if split == "train" and extract:
                # Ни один файл val/test отдельно не распаковывается.
                destination = OF / "video" / (name+".mp4")
                destination.parent.mkdir(exist_ok=True, parents=True)
                require(0 < info.size < 100*1024**2, "Ошибочный размер MP4")
                data = tar.extractfile(info).read()
                require(data[4:8] == b"ftyp" and len(data) == info.size, "Повреждён контейнер MP4")
                checksum = hashlib.sha256(data).hexdigest()
                if not destination.exists() or sha256(destination) != checksum:
                    capacity(len(data))
                    destination.write_bytes(data)
            rows.append([name, split, info.offset_data, info.size, checksum])
    require(seen == set(labels), "Неполный TAR")
    with (LOG / "of_inventory.csv").open("w", encoding="utf-8-sig", newline="") as file:
        out = csv.writer(file)
        out.writerow(["name", "split", "offset", "size", "sha256_train"])
        out.writerows(rows)
    print("Содержимое TAR", dict(counts), "распаковано train", counts["train"] if extract else 0)


def main():
    init()
    p = Parser(description=__doc__)
    p.add_argument("source", choices=("ue4", "omni", "inspect"), help="источник или проверка объёма")
    p.add_argument("--offline", action="store_true", help="без сети, из кэша и местных архивов")
    p.add_argument("--archive", type=Path, help="импорт исходного ZIP64 UE4 или TAR OF-Synthetic")
    p.add_argument("--full", action="store_true", help="полный TAR OF-Synthetic с проверкой SHA-256")
    p.add_argument("--extract-train", action="store_true", help="извлечь все train MP4 из полного TAR")
    p.add_argument("--workers", type=int, default=3, choices=(1, 2, 3, 4), help="число одновременных запросов UE4")
    args = p.parse_args()
    if args.archive:
        require(args.archive.is_file(), "Локальный архив не найден")
    if args.source == "inspect":
        print("Свободно ГиБ", round(shutil.disk_usage(ROOT).free/2**30, 2), "резерв ГиБ", MIN_FREE//2**30)
        for root, mask in ((UE, "frames/*/*.png"), (OF, "video/*/*.mp4")):
            print(root.name, "файлов", sum(1 for _ in root.glob(mask)))
        return
    if args.source == "ue4":
        require(not args.full and not args.extract_train, "UE4 обрабатывается диапазонами пилота")
        ue_download(local=args.archive or UE_ZIP, offline=args.offline, workers=args.workers)
        return
    from research.external_pilot import blocks, of_extract
    for fn in HASHES:
        if "caucafall" not in fn:
            annotation(fn, args.offline)
    archive = args.archive or OF_TAR
    if args.full or args.extract_train or args.archive:
        if not args.offline and not args.archive and not archive.exists():
            omni_download()
        else:
            require(archive.exists() and sha256(archive) == OF_SHA, "Проверьте SHA-256 TAR")
        inventory(archive, args.extract_train)
    elif not args.offline:
        blocks()
    of_extract(archive)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
