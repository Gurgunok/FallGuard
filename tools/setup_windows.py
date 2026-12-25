"""Подготовка локальной среды без изменения настроек наблюдения и базы."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv"
PYTHON = ENV / "Scripts/python.exe"
PENDING = ENV / ".fallguard-installing"
MARK = b"FallGuard dependencies pending\n"
sys.path.insert(0, str(ROOT / "tools"))
from setup_hashes import WHEELS


class Failure(Exception):
    pass


def options():
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    p.add_argument("--offline", action="store_true")
    p.add_argument("--wheelhouse", type=Path)
    p.add_argument("--model-cache", type=Path)
    p.add_argument("--no-models", action="store_true")
    p.add_argument("-h", "--help", action="store_true")
    result, unknown = p.parse_known_args()
    if unknown:
        raise Failure("Неизвестный параметр. Справка доступна по команде setup.cmd --help.")
    if result.help:
        print("setup.cmd [--offline] [--wheelhouse ПАПКА] [--model-cache ПАПКА] [--no-models]")
        print("Пути к локальным папкам задавайте в кавычках. --offline запрещает загрузку.")
        print("--no-models готовит только программу и программные проверки без моделей.")
        sys.exit(0)
    return result


def launch(interpreter, *arguments, limit=120):
    """Диагностика не выводит адреса частных зеркал и учётные данные посредников."""
    return subprocess.run(
        [str(interpreter), "-I", "-X", "utf8", *arguments],
        cwd=ROOT, timeout=limit, capture_output=True, check=False,
        text=True, encoding="utf-8", errors="replace",
    ).returncode


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate_host():
    if (sys.platform != "win32" or platform.python_implementation() != "CPython"
            or sys.version_info[:2] != (3, 14) or sys.maxsize < 2**32
            or platform.machine().upper() not in ("AMD64", "X86_64")
            or getattr(sys, "abiflags", "")):
        raise Failure("Для сборки нужен обычный CPython 3.14 x64 для Windows.")
    try:
        import tkinter
        import venv
        import ensurepip
    except ImportError:
        raise Failure("Проверьте установку компонентов Tcl/Tk, venv и pip в Python 3.14.")
    pinned = (ROOT / "requirements.txt").read_text(encoding="utf-8-sig").splitlines()
    if pinned != list(WHEELS):
        raise Failure("Список пакетов не совпадает с перечнем контрольных сумм. Проверьте комплект.")


def linked(path):
    return path.is_symlink() or path.is_junction()


def packages(args):
    wheelhouse = args.wheelhouse.resolve() if args.wheelhouse else None
    if linked(ENV):
        raise Failure("Папка .venv является ссылкой. Существующая среда оставлена без изменений.")
    if not ENV.exists():
        if wheelhouse and not wheelhouse.is_dir():
            raise Failure("Не найдена папка колёс Python. Проверьте путь --wheelhouse.")
        if args.offline and not wheelhouse:
            raise Failure("Для первой установки без сети укажите --wheelhouse и папку с колёсами.")
        print("Создание локальной среды .venv", flush=True)
        if launch(sys.executable, "-m", "venv", str(ENV)):
            raise Failure("Не удалось создать .venv. Проверьте права на папку, venv и pip.")
        PENDING.write_bytes(MARK)
    if not PYTHON.is_file() or launch(
        PYTHON, "-c",
        "import sys,pathlib; sys.exit(sys.prefix==sys.base_prefix or "
        "pathlib.Path(sys.prefix).resolve()!=(pathlib.Path.cwd()/'.venv').resolve())",
    ):
        raise Failure("Существующая .venv не является рабочей локальной средой. Используйте отдельную копию.")
    pending = PENDING.is_file() and PENDING.read_bytes() == MARK
    if pending:
        if wheelhouse and not wheelhouse.is_dir():
            raise Failure("Не найдена папка колёс Python. Проверьте путь --wheelhouse.")
        if args.offline and not wheelhouse:
            raise Failure("Укажите --wheelhouse для завершения начатой установки без сети.")
        print("Установка закреплённых версий пакетов с проверкой SHA-256", flush=True)
        with tempfile.TemporaryDirectory(prefix="fallguard-") as target:
            lock = Path(target) / "pinned.txt"
            lock.write_text("".join(f"{p} --hash=sha256:{h}\n" for p, h in WHEELS.items()),
                            encoding="ascii")
            source = ["--no-index", "--find-links", str(wheelhouse)] if wheelhouse else []
            if launch(PYTHON, "-m", "pip", "--isolated", "--disable-pip-version-check",
                      "--no-input", "--retries", "1", "--timeout", "30",
                      "install", "--only-binary=:all:", "--require-hashes",
                      *source, "-r", str(lock), limit=900):
                raise Failure("Установка пакетов не завершена. Проверьте сеть либо состав и "
                              "целостность колёс. Повторите запуск с --offline и --wheelhouse.")
    code = ("from importlib.metadata import version; import sys; "
            f"sys.exit(any(version(n)!=v for n,v in {list(s.split('==') for s in WHEELS)!r}))")
    if launch(PYTHON, "-c", code) or launch(PYTHON, "-m", "pip", "--isolated",
                                          "--disable-pip-version-check", "check"):
        raise Failure("Версии или зависимости среды не совпадают с комплектом. Существующие "
                      "пакеты не заменены. Подготовьте отдельную распакованную копию.")
    if launch(PYTHON, "-c", "import tkinter, av, numpy, cv2, mediapipe, onnxruntime; "
                             "from PySide6 import QtWidgets"):
        raise Failure("Пакеты установлены, но не загружаются. Проверьте системные библиотеки Windows.")
    if pending:
        PENDING.unlink()
    print(f"Проверены версии {len(WHEELS)} пакетов, зависимости и импорт модулей.", flush=True)


def import_file(cached, target, expected):
    if digest(cached) != expected:
        raise Failure("Контрольная сумма в кэше не совпадает для " + target.name)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        shutil.copyfile(cached, temporary)
        if digest(temporary) != expected:
            raise Failure("Ошибка копирования модели " + target.name)
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)


def models(args):
    sys.path.insert(0, str(ROOT / "src"))
    from model import FILES, HASHES
    temporal = json.loads((ROOT / "src/runtime_v4.json").read_text(encoding="utf-8-sig"))
    folder = ROOT / "models"
    if linked(folder):
        raise Failure("Каталог models является ссылкой. Подготовьте модели локально.")
    folder.mkdir(exist_ok=True)
    tests = [("temporal", folder / "temporal_active.npz", temporal["sha256"])]
    tests += [(name, FILES[name], HASHES[name]) for name in ("full", "yolo")]
    for name, target, expected in tests:
        if linked(target):
            raise Failure("Нужен обычный файл модели " + target.name)
        if not target.exists():
            cached = args.model_cache / target.name if args.model_cache else None
            if cached and cached.is_file():
                import_file(cached, target, expected)
            elif name == "temporal":
                raise Failure("Отсутствуют параметры регрессии. Укажите проверенную папку --model-cache.")
            elif args.offline:
                raise Failure("В локальном кэше нет " + target.name + ". Задайте --model-cache.")
            else:
                print("Получение модели " + target.name, flush=True)
                if target.with_suffix(".part").exists():
                    raise Failure("Найден незавершённый файл модели. Проверьте папку models.")
                code = ("import sys,runpy; sys.path.insert(0,'src'); "
                        "runpy.run_module('model', run_name='__main__')")
                if launch(PYTHON, "-c", code, "--name", name, limit=150):
                    raise Failure("Не удалось получить или проверить " + target.name +
                                  ". Проверьте связь либо задайте --offline и --model-cache.")
        if not target.is_file() or digest(target) != expected:
            raise Failure("Не совпала SHA-256 файла " + target.name +
                          ". Файл не заменён. Проверьте локальный кэш.")
        print("Проверено по SHA-256", target.name)


def main():
    args = options()
    validate_host()
    packages(args)
    if args.no_models:
        print("Проверка моделей пропущена по параметру --no-models. Распознавание не проверено.")
    else:
        models(args)
    print('Готово. Для изолированного сеанса выполните .\\start.cmd --db ":memory:"')


if __name__ == "__main__":
    try:
        main()
    except Failure as exc:
        sys.exit(str(exc))
    except subprocess.TimeoutExpired:
        sys.exit("Превышено время ожидания. Повторите установку с проверенным локальным кэшем.")
    except (OSError, ValueError, ImportError) as exc:
        sys.exit("Невозможно завершить установку. Проверьте права, свободное место и состав копии. "
                 f"Тип ошибки — {type(exc).__name__}.")
