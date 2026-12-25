"""Точка входа FallGuard. Приложение использует PySide6."""
import sys


def main():
    try:
        from main_window import main as launch
    except ImportError as exc:
        print(f"Не удалось загрузить компонент {exc.name or 'FallGuard'}. "
              "Проверьте установку через setup.cmd.", file=sys.stderr)
        return 2
    return launch()


if __name__ == "__main__":
    raise SystemExit(main())
