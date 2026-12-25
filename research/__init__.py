"""Вспомогательные исследования. Рабочее приложение этот пакет не импортирует."""
from pathlib import Path
import sys

# Основное окно и консоль запускаются как сценарии из src. Используем те же
# модули, не создавая вторых экземпляров через импорты вида src.pipeline.
SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
