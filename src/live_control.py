"""Супервизор запущенной пользователем камеры. Отдельная шкала сбоев, без сетевых вызовов."""
from contextlib import closing
import threading
import time


def supervised(index,stop,health,*,device_id=None,auto=False,source=None,model=None,
               delays=(1.,2.,4.),clock=time.monotonic,on_gap=None):
    """Защита ожидания держит прежнюю сессию. При новом потоке трекер создаётся заново."""
    from camera import live,resolve,LOST
    source=source or live
    health.start()
    current=None
    finished=threading.Event()
    def supervise():
        while not finished.wait(.08):
            if stop.is_set():
                if current is not None:current.set()
                health.stop()
                return
            health.tick()
            if health.state=='disconnected' and current is not None:
                current.set()
    watchdog=threading.Thread(target=supervise,daemon=True,name='Свежесть камеры')
    watchdog.start()
    highest=0
    last_ms=-1
    first=None
    retries=0
    try:
        while not stop.is_set():
            token=threading.Event()
            token.frame_timeout=health.timeout
            token.low_options=getattr(health,"low_options",None)
            token.device_id=device_id
            token.on_capture=health.frame
            current=token
            offset=highest
            baseline=None
            caught=LOST
            try:
                if device_id:
                    index,_=resolve(device_id)
                with closing(source(index,token) if model is None else source(index,token,model)) as stream:
                    for item in stream:
                        if stop.is_set() or token.is_set():break
                        # Подставные потоки могут отдавать сразу измерения, без обработчика захвата.
                        if health.last is None or not getattr(token,'native',False):
                            health.frame()
                        if first is None:first=clock()
                        if baseline is None:
                            baseline=0 if last_ms<0 else max(last_ms+1,round((clock()-first)*1000))-item.ms
                        item.ms+=baseline
                        if item.ms<=last_ms:raise RuntimeError('Нарушена шкала времени камеры.')
                        last_ms=item.ms
                        if item.incident:
                            item.incident+=offset
                            highest=max(highest,item.incident)
                        if getattr(item,'diagnostic',None):
                            snap=item.diagnostic
                            snap['ms']=item.ms
                            snap['history']=[dict(row,t=row['t']+baseline) for row in snap.get('history',[])]
                        if health.state=='live':retries=0
                        yield item
            except (RuntimeError,TimeoutError,OSError) as exc:
                if isinstance(exc,FileNotFoundError):raise
                if isinstance(exc,RuntimeError) and str(exc) and 'А'<=str(exc)[0].upper()<='Я':
                    caught=str(exc)
            finally:
                token.set()
                current=None
            if stop.is_set():break
            if on_gap:on_gap()
            health.temporary()
            while not stop.is_set() and health.outage_since is None:
                health.tick()
                stop.wait(.05)
            if stop.is_set():break
            if not (auto and device_id and retries<len(delays)):
                health.failed()
                raise RuntimeError(caught)
            health.retry()
            if stop.wait(delays[retries]):break
            retries+=1
    finally:
        finished.set()
        if current is not None:current.set()
        watchdog.join(.4)
        if stop.is_set():health.stop()

