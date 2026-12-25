"""Две непересекающиеся группы проверок. Во время тестов выход в сеть запрещён."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WITH_WEIGHTS = {
    "test_motion.Movement.test_frame_sampling_and_privacy",
    "test_temporal_runtime.TemporalTests.test_live_and_window_agree",
}


def flatten(tests):
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            yield from flatten(test)
        else:
            yield test


def no_network(event, args):
    if event == "socket.connect":
        raise RuntimeError("В тестовом процессе сетевые подключения отключены")


def no_capture(*args, **kwargs):
    raise AssertionError("В тестах используются только подставные источники")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("base", "models"):
        sys.exit("Укажите группу base или models.")
    models = sys.argv[1] == "models"
    os.chdir(ROOT)
    os.environ.pop("TELEGRAM_BOT_TOKEN", None)
    os.environ.pop("TELEGRAM_CHAT_ID", None)
    sys.addaudithook(no_network)
    tests = list(flatten(unittest.defaultTestLoader.discover(str(ROOT / "tests"))))
    if not WITH_WEIGHTS <= {test.id() for test in tests}:
        sys.exit("Изменились имена проверок с весами. Уточните разбиение.")
    chosen = unittest.TestSuite(test for test in tests if (test.id() in WITH_WEIGHTS) == models)
    print("Тестов в группе", chosen.countTestCases(), "из", len(tests), flush=True)
    with patch("cv2.VideoCapture", new=no_capture):
        result = unittest.TextTestRunner(verbosity=2).run(chosen)
    if not result.wasSuccessful() or result.skipped:
        sys.exit("Обнаружены ошибки или пропущенные проверки.")
    if models:
        # Загрузка и вычисление на пустом тестовом кадре. Проверка не оценивает качество.
        import numpy as np
        from pipeline import process
        pixels = np.zeros((480, 640, 3), dtype=np.uint8)
        row, = process([(1, 0, pixels)])
        if row.event is not None or row.ms != 0:
            sys.exit("Неожиданный результат на пустом кадре.")
        print("Обе модели оценки позы обработали пустой кадр без тревоги.")


if __name__ == "__main__":
    main()
