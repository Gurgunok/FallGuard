"""Контракты внешних источников на локальных примерах, без сети и исходных записей."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / "src"))
from research import external
from research import external_download as dl
from research import external_real


class ExternalTests(unittest.TestCase):
    def setUp(self):
        dl.LOG.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=dl.LOG)
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)

    def test_stratified_ue4(self):
        """Одна камера и 40 разных номеров анимаций с балансом 20 + 20."""
        selected = dl.ue_selection()
        self.assertEqual(selected, dl.ue_selection())
        self.assertEqual(len({n for cls, n, cam in selected}), 40)
        self.assertEqual({cam for cls, n, cam in selected}, {1})
        self.assertEqual(sum(cls in dl.CLASSES[:3] for cls, n, cam in selected), 20)
        self.assertEqual({cls for cls, n, cam in selected}, set(dl.CLASSES))

    def test_views_are_one_animation(self):
        """Два ракурса одной анимации имеют общий ключ группировки."""
        sample = dict(sequence="test", animation="15", frames="8", action="Faint", pilot="0")
        a = external.ue_row(dict(sample, camera="1"))
        b = external.ue_row(dict(sample, camera="2"))
        self.assertEqual(a["group"], b["group"])
        self.assertTrue(b["excluded"])
        self.assertEqual(a["fall_start_ms"], "")

    def test_rgb_folder_order(self):
        """Кадр 10 идёт после 9, метки времени получены из индексов."""
        row = dict(source="UE4", path=self.temp.relative_to(ROOT).as_posix(), frames=11)
        for i in range(11, 0, -1):
            valid, buf = cv2.imencode(".png", np.full((4, 4, 3), i, dtype=np.uint8))
            self.assertTrue(valid)
            buf.tofile(self.temp / f"1_10_{i}_Task.png")
        with patch.object(external, "UE", self.temp):
            seq = list(external.frames(row))
        self.assertEqual([int(im[0, 0, 0]) for i, t, im in seq], list(range(1, 12)))
        self.assertEqual([t for i, t, im in seq], list(range(0, 1100, 100)))

    def test_missing_frame(self):
        """Пропуск в папке не превращается в непрерывную запись."""
        row = dict(source="UE4", path=self.temp.relative_to(ROOT).as_posix(), frames=2)
        (self.temp / "1_10_1_Task.png").touch()
        with patch.object(external, "UE", self.temp), self.assertRaises(ValueError):
            list(external.frames(row))

    def test_taxonomy(self):
        """Переход к падению, последующая поза и намеренное действие различаются."""
        for code, action, y in ((1, "fall", 1), (2, "fallen", ""), (5, "lie_down", 0),
                                (6, "lying", 0), (9, "unknown", "")):
            segments = [dict(label=str(code), start="0.625", end="1.25")]
            row = external.omni_row("test/a", segments, "train", set())
            self.assertEqual((row["label"], row["truth"]), (action, y))
            self.assertEqual(row["fall_start_ms"], 625 if code == 1 else "")
            self.assertEqual(row["fall_end_ms"], 1250 if code == 1 else "")

    def test_no_test_subject_in_train(self):
        """Запись официальной контрольной части отклоняется при включении в обучение."""
        segments = [dict(label="1", start="0", end="1")]
        for split in ("val", "test"):
            with self.assertRaises(ValueError):
                external.omni_row("fall/a", segments, split, {"fall/a"})

    def test_pilot_rejects_repeated_views(self):
        """Проверяется уникальность групп, даже при разных именах файлов."""
        rows = [dict(source=s, truth=str(y), group=f"{s}-{y}-{i}", split="train",
                     status="decoded", excluded="") for s in ("UE4", "OmniFall")
                for y in (0, 1) for i in range(20)]
        with patch.object(external, "read_csv", return_value=rows):
            self.assertEqual(len(external.pilot()), 80)
            rows[3]["group"] = rows[4]["group"]
            with self.assertRaises(ValueError):
                external.pilot()

    def test_held_out_subject_check(self):
        """Пересечение разных событий одного человека в cs train и test недопустимо."""
        def fake(path):
            if str(path).startswith("labels"):
                return [{"dataset": "caucafall", "subject": "2", "path": key} for key in ("a", "b")]
            return [{"path": "a"}] if str(path).endswith("train.csv") else [{"path": "b"}]
        with patch.object(external_real, "annotation", side_effect=lambda n, off: n), \
                patch.object(external_real, "read_csv", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "Пересечение участников"):
                external_real.partitions(True)

    def test_zip_window(self):
        """Каталог и выбранная запись ZIP доступны без скачивания промежуточного блока."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("a.png", b"first")
            archive.writestr("b.png", b"second")
        data = buf.getvalue()
        with zipfile.ZipFile(buf) as archive:
            start = archive.getinfo("b.png").header_offset
            directory = archive.start_dir
        view = dl.ZipWindow(data[directory:], data[start:directory], start, len(data))
        with zipfile.ZipFile(view) as archive:
            self.assertEqual(archive.read("b.png"), b"second")
            with self.assertRaises(ValueError):
                archive.read("a.png")

    def test_partial_range(self):
        """Догружается только недостающий остаток, повторный запуск использует кэш."""
        dest = self.temp / "range.bin"
        dest.with_suffix(".bin.part").write_bytes(b"abc")
        answer = io.BytesIO(b"de")
        answer.status = 206
        answer.headers = {"Content-Range": "bytes 8-9/15"}
        with patch.object(dl, "urlopen", return_value=answer) as fetch, patch.object(dl, "capacity"):
            for _ in range(2):
                dl.grab("https://example.invalid/", dest, 5, 10, 15)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args[0].get_header("Range"), "bytes=8-9")
        self.assertEqual(dest.read_bytes(), b"abcde")

    def test_reserve(self):
        """Проверка запаса свободного места работает до сетевого запроса."""
        with patch.object(dl.shutil, "disk_usage") as disk:
            disk.return_value.free = dl.MIN_FREE + 3
            dl.capacity(3)
            with self.assertRaises(ValueError):
                dl.capacity(4)


if __name__ == "__main__":
    unittest.main()
