"""Автономные проверки состава, разметки и декодирования V4 без внешнего трафика."""
import json
import struct
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / "src"))
from research import expand
from research import expand_avi
from research import expand_audit
from research import expand_real
from research import external_download


def riff(kind, payload):
    return kind + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)


def tiny_dib(declared=3, height=2, rate=25):
    # Техническая матрица 3 × 2, строки по 9 байт с дополнением до 12.
    head = struct.pack("<14I",40000,0,0,0,declared,0,1,24,3,abs(height),0,0,0,0)
    stream = struct.pack("<4s4sIHH8I4h", b"vids", b"DIB ",0,0,0,0,1,rate,0,declared,24,0,0,0,0,3,2)
    bmp = struct.pack("<IiiHHIIiiII",40,3,height,1,24,0,24,0,0,0,0)
    desc = riff(b"LIST", b"strl" + riff(b"strh", stream) + riff(b"strf", bmp))
    data = b"".join(riff(b"00db",bytes([i])*9+bytes(3)+bytes([i+10])*9+bytes(3)) for i in range(3))
    return riff(b"RIFF",b"AVI "+riff(b"LIST",b"hdrl"+riff(b"avih",head)+desc)+
                riff(b"JUNK",b"x")+riff(b"LIST",b"movi"+data))


class ExpansionTests(unittest.TestCase):
    def test_strata(self):
        """Из 200 действий половина положительна, камеры и номера не повторяются."""
        selected = expand.plan()
        self.assertEqual(len(selected), 200)
        self.assertEqual({n for c,n,v in selected},set(range(1,201)))
        self.assertEqual({v for c,n,v in selected},{1})
        self.assertEqual(Counter(c for c,n,v in selected),
                         {"Faint":34,"Slip":34,"Stumble":32,"kneel":50,"Sleep":50})
        self.assertEqual(selected[:40],external_download.ue_selection())

    def test_disk_reserve(self):
        """Запись запрещается до исчерпания резерва."""
        with patch.object(expand.shutil,"disk_usage") as disk:
            disk.return_value.free = expand.RESERVE+1024**3+123
            expand.reserve(123)
            with self.assertRaises(ValueError):
                expand.reserve(124)

    def test_dedup(self):
        """Совпавший фон и разные направления движения не объединяют два ролика."""
        a = np.zeros((9,16,16),np.int16)
        b = a+1
        rows = [dict(sequence=s) for s in ("a","b","c")]
        motion = np.array([3/5,4/5],np.float32)
        found = list(expand_audit.pairs(rows,[(a,motion),(b,motion),(b+1,-motion)]))
        probable = [(r["first"],r["second"]) for r in found if r["probable_duplicate"]]
        self.assertEqual(probable,[("a","b")])

    def test_dib_uncompressed(self):
        """Несжатый AVI с заполнением строк даёт одинаковые BGR и PTS через два декодера."""
        expand.LOG.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=expand.LOG) as tmp:
            path = Path(tmp)/"Пример.avi"
            path.write_bytes(tiny_dib())
            expected = list(expand_avi.frames(path))
            self.assertEqual([(i,t) for i,t,b in expected], [(1,0),(2,40),(3,80)])
            self.assertEqual(expected[0][2].shape,(2,3,3))
            self.assertEqual(expected[0][2][:,0,0].tolist(),[10,0])
            with patch.object(expand, "REAL", Path(tmp)):
                actual = list(expand.frames(dict(source="Le2i", path=path.relative_to(ROOT).as_posix())))
            self.assertEqual(len(actual), len(expected))
            for a,b in zip(actual,expected):
                self.assertEqual(a[:2],b[:2])
                np.testing.assert_array_equal(a[2],b[2])

    def test_dib_top_down(self):
        """У DIB с отрицательной высотой первая строка остаётся верхней."""
        expand.LOG.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=expand.LOG) as tmp:
            path = Path(tmp)/"Ввод.avi"
            path.write_bytes(tiny_dib(height=-2, rate=20))
            seq = list(expand_avi.frames(path))
            self.assertEqual(seq[-1][1],100)
            self.assertEqual(seq[0][2][:,0,0].tolist(),[0,10])

    def test_dib_wrong_length(self):
        """Неверная длина видеопотока отклоняется."""
        expand.LOG.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=expand.LOG) as tmp:
            path = Path(tmp)/"Обрыв.avi"
            path.write_bytes(tiny_dib(declared=5))
            with self.assertRaises(ValueError):
                list(expand_avi.frames(path))

    def test_temporal_labels(self):
        """Начало и конец извлекаются только из кода 1. Код 2 не создаёт переход."""
        fallen = dict(subject="3", label="2", start="0.5", end="1.0")
        transition = dict(subject="3", label="1", start="0.125", end="0.5")
        first = expand_real.descriptor("Home_01/video_2",[fallen],"val")
        second = expand_real.descriptor("Home_01/video_2",[fallen,transition],"val")
        self.assertEqual((first["truth"],first["fall_start_ms"]),(0,""))
        self.assertEqual((second["truth"],second["fall_start_ms"],second["fall_end_ms"]),(1,125,500))
        self.assertEqual(json.loads(second["segments"]),[[1,125,500],[2,500,1000]])

    def test_split_restriction(self):
        """Попытка получить test вместо train отклоняется до обращения к файлам."""
        with self.assertRaises(ValueError):
            expand._real_partition("test")

    def test_duplicates(self):
        """Для двух равных файлов выбирается меньший номер без просмотра действий."""
        same = dict(digest="same",split="train",truth="1")
        rows = {"room/video_12":same.copy(),"room/video_3":same.copy()}
        expand_real.mark_duplicates(rows)
        self.assertEqual(rows["room/video_3"]["excluded"],"")
        self.assertEqual(rows["room/video_12"]["excluded"],"Копия SHA-256 room/video_3")
        rows["room/video_12"]["split"]="test"
        with self.assertRaises(ValueError):
            expand_real.mark_duplicates(rows)

    def test_atomic_checkpoints(self):
        """Повторная проверка не заменяет полную выборку неполной."""
        expand.LOG.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=expand.LOG) as tmp:
            path=Path(tmp)/"Пример.csv"
            rows=[dict(frames=1,sequence="x"),dict(frames=2,sequence="y")]
            expand.external.save_csv(path,rows)
            before=path.read_bytes()
            expand.checkpoint(rows[:1],path,2,0,[])
            self.assertEqual(before,path.read_bytes())

    def test_repeated_person(self):
        """Две записи одного человека в разных частях являются утечкой."""
        samples = [dict(dataset="le2i",path=k,subject="3") for k in ("a","b")]
        def fake(path):
            if "labels" in path.parts:
                return samples
            return [{"path":"a" if path.stem=="train" else "b"}]
        with patch.object(expand_real,"read_csv",side_effect=fake), \
                patch.object(expand_real,"sha256",side_effect=lambda p:expand_real.EXPECTED[p.relative_to(expand_real.REAL).as_posix()]):
            with self.assertRaisesRegex(ValueError,"Пересечение участников"):
                expand_real.partitions(True)

    def test_escaped_path(self):
        """Видео вне каталога Le2i нельзя передать тестовой функции."""
        with self.assertRaisesRegex(ValueError,"Неизвестный источник"):
            list(expand.frames({"source":"Le2i","path":"data_external/UE4/video.avi"}))


if __name__ == "__main__":
    unittest.main()
