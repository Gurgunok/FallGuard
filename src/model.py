"""Проверка локального кэша. Сеть используется только при явном запуске этого файла."""
import hashlib
from pathlib import Path
from urllib.request import urlopen
from arguments import Parser

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'models/pose_landmarker_lite.task'  # исходная V1
FULL = ROOT / 'models/pose_landmarker_full.task'
DIGEST = '59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a'
HASHES={'lite':DIGEST,
        'full':'5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1',
        'heavy':'64437af838a65d18e5ba7a0d39b465540069bc8aae8308de3e318aad31fcbc7b',
        'yolo':'84159992482a6011cea95f352180cdef6088808c11872a823e2f2a868a31d0b9'}
FILES={k:ROOT/'models'/('yolo11n-pose.onnx' if k=='yolo' else 'pose_landmarker_'+k+'.task') for k in HASHES}


def checked(path=FULL):
    if not Path(path).is_file():
        raise FileNotFoundError('Нет весов модели. Запустите python src/model.py с доступом к сети.')
    data=Path(path).read_bytes()
    for k,file in FILES.items():
        if Path(path).resolve()==file.resolve() and hashlib.sha256(data).hexdigest()!=HASHES[k]:
            raise ValueError(f'Некорректная модель. Повторите python src/model.py --name {k}.')
    return data


def prepare(k):
    path=FILES[k]
    link=('https://huggingface.co/unileon-robotics/YOLO11-ONNX/resolve/main/yolo11n-pose.onnx'
          if k=='yolo' else 'https://storage.googleapis.com/mediapipe-models/pose_landmarker/'
          f'pose_landmarker_{k}/float16/1/pose_landmarker_{k}.task')
    try:
        checked(path)
    except (FileNotFoundError,ValueError):
        path.parent.mkdir(parents=True,exist_ok=True)
        with urlopen(link,timeout=120) as r:
            data=r.read()
        if hashlib.sha256(data).hexdigest()!=HASHES[k]:
            raise SystemExit('Ошибка проверки загруженной модели.')
        tmp=path.with_suffix('.part')
        tmp.write_bytes(data)
        tmp.replace(path)
    print('Проверено SHA-256',path.name,HASHES[k])


if __name__=='__main__':
    parser=Parser(description=__doc__)
    parser.add_argument('--name',choices=[*FILES,'all'],default='full',help='модель, по умолчанию Full')
    k=parser.parse_args().name
    for name in FILES if k=='all' else [k]:
        prepare(name)
