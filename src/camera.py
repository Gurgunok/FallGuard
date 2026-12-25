"""Захват только по воле оператора. Одна актуальная картинка, без записи на диск."""
from collections import deque
from contextlib import closing
import multiprocessing as mp
import subprocess
import hashlib
import threading
import time
import sys
import cv2
from model import FULL as MODEL

NO_CAMERA = 'Камера недоступна. Проверьте индекс, разрешения Windows и другие приложения.'
LOST = 'Нет кадров с камеры. Проверьте подключение и нажмите «Переподключить».'


def _pnp():
    """Перечисление устройств PnP, без открытия камеры и без перебора VideoCapture."""
    if sys.platform != 'win32':
        return []
    try:
        cmd = ('[Console]::OutputEncoding=[Text.Encoding]::UTF8; '
               'Get-PnpDevice -PresentOnly | Where-Object {$_.Class -in @("Camera","Image")} '
               '| Select-Object -ExpandProperty FriendlyName')
        res = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',cmd],
                             timeout=10, capture_output=True, encoding='utf8', errors='replace',
                             creationflags=subprocess.CREATE_NO_WINDOW)
        return [s.strip() for s in res.stdout.splitlines() if s.strip()] if not res.returncode else []
    except (OSError,subprocess.TimeoutExpired):
        return []


class DeviceName(str):
    """Имя только для показа. Идентификатор не попадает в сообщения и протоколы."""
    def __new__(cls,label,index,device_id,backend):
        obj=str.__new__(cls,label)
        obj.index=index
        obj.device_id=device_id
        obj.backend=backend
        return obj


def _catalog(api):
    from cv2_enumerate_cameras import enumerate_cameras
    items=list(enumerate_cameras(api))
    seen=[str(i.path or '').strip().casefold() for i in items]
    result=[]
    for item,path in zip(items,seen):
        uid=None
        if path and seen.count(path)==1:
            uid=str(api)+'-'+hashlib.sha256(path.encode('utf-8')).hexdigest()
        result.append(DeviceName(str(item.name or 'Камера'),int(item.index),uid,api))
    return result


def devices():
    """Перечисление через тот же backend без открытия или перебора камер."""
    if sys.platform!='win32':return []
    for api in (cv2.CAP_DSHOW,cv2.CAP_MSMF):
        try:
            values=_catalog(api)
            if values:return values
        except (ImportError,OSError,RuntimeError,ValueError,NotImplementedError):
            continue
    return _pnp()


def resolve(device_id, catalog=None):
    if not device_id:raise RuntimeError('Для автоматического повтора нужен идентификатор устройства.')
    matches=[d for d in (devices() if catalog is None else catalog) if getattr(d,'device_id',None)==device_id]
    if len(matches)!=1:
        raise RuntimeError('Выбранная камера не найдена однозначно. Обновите список.')
    return matches[0].index,matches[0].backend


def _read(index, factory, clock, publish, cancel, device_id=None, backend_only=None):
    """Единственный владелец дескриптора. Пробуем резерв при отказе первого кадра."""
    for backend in ((backend_only,) if backend_only is not None else (cv2.CAP_DSHOW,cv2.CAP_MSMF)):
        cap=None
        started=False
        try:
            if cancel.is_set():
                return
            if device_id and resolve(device_id)!=(index,backend):
                raise RuntimeError(NO_CAMERA)
            cap=factory(index,backend)
            if not cap.isOpened():
                continue
            if device_id and resolve(device_id)!=(index,backend):
                raise RuntimeError(NO_CAMERA)
            while not cancel.is_set():
                ok,frame=cap.read()
                stamp=clock()
                if not ok or frame is None or not frame.size:
                    break
                started=True
                publish((stamp,frame))
        except (OSError,cv2.error,RuntimeError):
            pass
        finally:
            if cap is not None:
                cap.release()
        if started:
            publish(LOST)
            return
    publish(NO_CAMERA)


def _child(index,pipe,stop,factory,clock,device_id=None,backend_only=None):
    """Передача по запросу исключает накопление кадров в канале IPC."""
    latest=deque(maxlen=1)
    ready=threading.Event()
    def publish(value):
        latest.append(value)
        ready.set()
    reader=threading.Thread(target=_read,args=(index,factory or cv2.VideoCapture,
                            clock,publish,stop,device_id,backend_only),daemon=True)
    reader.start()
    try:
        while not stop.is_set():
            if not pipe.poll(.05):
                continue
            pipe.recv()
            while not stop.is_set() and not latest:
                ready.wait(.05)
                ready.clear()
            if stop.is_set():
                break
            value=latest.pop()
            pipe.send(value)
            if isinstance(value,str):
                break
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        stop.set()
        reader.join(.8)
        pipe.close()


def frames(index,stop,*,factory=None,clock=time.monotonic_ns,timeout=8,isolated=False,device_id=None):
    """Отдельный процесс для драйвера. Подставной источник для тестов работает в потоке."""
    if not isinstance(index,int) or index < 0:
        raise ValueError('Укажите неотрицательный номер устройства.')
    if stop.is_set():
        return
    backend_only=None
    if device_id:
        index,backend_only=resolve(device_id)
    elif factory is None and sys.platform=='win32':
        # Ручной индекс определён для DirectShow. Нельзя пробовать другой индекс или API молча.
        backend_only=cv2.CAP_DSHOW
    isolated=isolated or factory is None
    ctx=mp.get_context('spawn')
    parent,child=ctx.Pipe()
    quit_event=ctx.Event() if isolated else threading.Event()
    runner=ctx.Process if isolated else threading.Thread
    worker=runner(target=_child,args=(index,child,quit_event,factory,clock,device_id,backend_only),daemon=True)
    worker.start()
    if isolated:
        child.close()
    origin=None
    last=-1
    n=0
    try:
        while not stop.is_set():
            parent.send(True)
            deadline=time.monotonic()+timeout
            while not parent.poll(.05):
                if stop.is_set():
                    return
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError(LOST if n else NO_CAMERA)
            sample=parent.recv()
            if isinstance(sample,str):
                raise RuntimeError(sample)
            stamp,frame=sample
            if stop.is_set():
                break
            if origin is None:
                origin=stamp
            ms=(stamp-origin)//1_000_000
            if ms<=last:
                continue
            if factory is None and (time.monotonic_ns()-stamp)>400_000_000:
                raise RuntimeError(LOST)
            n+=1
            last=ms
            monitor=getattr(stop,'on_capture',None)
            if monitor is not None:
                stop.native=True
                monitor()
            yield n,ms,frame
    except (EOFError,BrokenPipeError,OSError) as exc:
        if not stop.is_set():
            raise RuntimeError(LOST if n else NO_CAMERA) from exc
    finally:
        quit_event.set()
        parent.close()
        worker.join(1.3)
        if isolated:
            if worker.is_alive():
                worker.terminate()
                worker.join(2)
            worker.close()


def live(index,stop,model=MODEL,*,factory=None,clock=time.monotonic_ns,processor=None):
    """Каждое открытие создаёт новый трек. Ошибка чтения не создаёт позу."""
    from pipeline import process
    with closing(frames(index,stop,factory=factory,clock=clock,
                        timeout=max(.25,float(getattr(stop,'frame_timeout',8))),
                        device_id=getattr(stop,'device_id',None))) as stream:
        if processor:yield from processor(stream,model)
        else:yield from process(stream,model,low_options=getattr(stop,'low_options',None))
