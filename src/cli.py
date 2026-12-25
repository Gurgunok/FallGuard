"""Локальный анализ видео и немедленная запись событий."""
from arguments import Parser
from contextlib import closing
import sys
import threading
from pathlib import Path
from time import perf_counter
from journal import DEFAULT_DB, Journal, EVENTS
from playback import media_id
from pipeline import analyze, demo, MODEL


def camera_stream(db,run,index,stop,model):
    """Ручной режим без подмены устройства. Только поток консоли обращается к журналу."""
    from queue import SimpleQueue
    from camera_health import Health, register, outage_event
    from live_control import supervised
    updates=SimpleQueue()
    def transition(state,event,seconds):
        if event:
            updates.put((event,seconds))
        if state=='disconnected':
            print('Наблюдение прервано. Проверьте подключение камеры.',flush=True)
    def sync():
        while not updates.empty():
            outage_event(db,run,*updates.get_nowait())
    health=Health(on_change=transition)
    health.low_options=db.low_options()
    register(db.db,health,run)
    source=supervised(index,stop,health,model=model)
    try:
        for item in source:
            sync()
            yield item
    finally:
        stop.set()
        source.close()
        health.stop()
        sync()


def main():
    parser = Parser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument('video',nargs='?',metavar='ВИДЕО',type=Path,help='путь к локальному файлу')
    src.add_argument('--demo',action='store_true',help='схема с заданными координатами')
    src.add_argument('--batch',type=Path,metavar='ПАПКА',help='анализ папки без уведомлений')
    parser.add_argument('--out',type=Path,metavar='CSV',help='таблица итогов для --batch')
    src.add_argument('--webcam',action='store_true',help='режим камеры с подтверждением запуска')
    parser.add_argument('--camera-index',type=int,default=0,metavar='N',
                        help='индекс камеры OpenCV, по умолчанию 0')
    parser.add_argument('--check', action='store_true',
                        help='при --webcam проверить готовность без включения камеры')
    parser.add_argument('--db',type=Path,metavar='ФАЙЛ',default=DEFAULT_DB,help='журнал SQLite')
    parser.add_argument('--model',type=Path,metavar='ФАЙЛ',default=MODEL,help='веса MediaPipe')
    args = parser.parse_args()
    if not 0 <= args.camera_index <= 99 or (args.camera_index and not args.webcam):
        parser.error('Индекс камеры должен быть в диапазоне от 0 до 99.')
    if args.batch:
        from batch import analyze_folder,export_csv
        try:
            rows=analyze_folder(args.batch)
            if args.out:
                if args.out.exists() or args.out.suffix.lower()!='.csv':
                    raise ValueError('Укажите новое имя файла CSV.')
                export_csv(args.out,rows)
            print('Обработано файлов:',len(rows),'с ошибками:',sum(bool(r['error']) for r in rows))
            return int(any(r['error'] for r in rows))
        except (ValueError,OSError) as exc:
            print('Ошибка анализа папки.',exc,file=sys.stderr)
            return 1
    if args.out:
        parser.error('Экспорт общей таблицы доступен для папки.')
    stop = threading.Event()
    if args.webcam:
        print(f'Веб-камера № {args.camera_index} выключена. После запуска действуют настройки журнала.')
        print('Сохранение и передача фрагментов возможны только при разрешении и только со скелетом.')
        if args.check:
            return 0
        if not sys.stdin.isatty():
            print('Для запуска нужен ввод в локальной консоли.', file=sys.stderr)
            return 2
        try:
            if input('Введите ПУСК для включения камеры. Остановка по Ctrl+C. ').strip() != 'ПУСК':
                print('Камера осталась выключенной.')
                return 0
        except (KeyboardInterrupt, EOFError):
            return 0
    start = perf_counter()
    n = unknown = alerts = 0
    try:
        with Journal(args.db, simulation=args.check or not args.webcam) as db:
            run = db.start(f'Веб-камера № {args.camera_index}' if args.webcam else
                           args.video or 'Схема движения',
                           camera_index=args.camera_index if args.webcam else None,
                           origin='test' if args.check else 'camera' if args.webcam else 'synthetic' if args.demo else 'upload',
                           media_id=media_id(args.video) if args.video else None)
            stream = (camera_stream(db,run,args.camera_index,stop,args.model) if args.webcam else
                      demo() if args.demo else analyze(args.video,args.model,low_options=db.low_options()))
            last_report = 0.
            with closing(stream):
                for item in stream:
                    n += 1
                    unknown += item.pose is None
                    new=[]
                    if item.event:
                        key = db.record(run,item,new_alerts=new)
                        alerts += item.event == 'alert'
                        print(f'{item.ms} мс | № {key} | {EVENTS[item.event]}', flush=True)
                    if args.webcam:
                        try:
                            db.media.feed(run,item,new)
                        except Exception:
                            print('Не удалось подготовить запись. История событий ведётся отдельно.',file=sys.stderr)
                    now = perf_counter()
                    if args.webcam and now - last_report >= 1:
                        last_report = now
                        h, w = item.frame.shape[:2]
                        print(f'Камера активна • {w} × {h} • {n/(now-start):.1f} кадр/с • {item.state}',
                              flush=True)
            if n:
                db.update_metrics(run,item.ms,n,n-unknown,n/max(.001,perf_counter()-start))
        print(f'Кадров {n}, без позы {unknown}, тревог {alerts}, {n/(perf_counter()-start):.2f} кадр/с')
        return 0
    except KeyboardInterrupt:
        print('Анализ остановлен.')
        return 0
    except Exception as exc:
        print(f'Ошибка анализа. {exc}',file=sys.stderr)
        return 1
    finally:
        stop.set()
        if 'stream' in locals() and hasattr(stream,'close'):
            stream.close()


if __name__ == '__main__':
    raise SystemExit(main())
