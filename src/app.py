"""Запуск приложения FallGuard."""

import sys


def __getattr__(name):
    # Совместимость с проверками V3 без импорта Tk при обычном старте.
    if name in {"App","SAMPLE","Journal"}:
        import app_v3
        return getattr(app_v3,name)
    raise AttributeError(name)


def main():
    if "--legacy" in sys.argv[1:]:
        sys.argv.remove("--legacy")
        from app_v3 import main as legacy
        return legacy()

    try:
        from app_v4 import main as current
    except ImportError:
        print("Не удалось загрузить компоненты FallGuard. "
              "Проверьте установку по README. Панель Tk доступна через start.cmd --legacy.",
              file=sys.stderr)
        return 2
    return current()


if __name__=="__main__":
    raise SystemExit(main())

