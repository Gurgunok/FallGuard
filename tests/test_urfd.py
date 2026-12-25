"""Локальные проверки сетевой логики на имитации ответа сервера. Данные не отправляются."""
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(HERE / "src"))
from research import urfd_download as urfd


class Reply(io.BytesIO):
    def __init__(self, data, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Length": str(len(data)), **headers}


class TestDownload(unittest.TestCase):
    def setUp(self):
        tmp = HERE / "evidence" / "acquisition"
        tmp.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.dest = self.base / "fall-01-data.csv"
        self.part = self.dest.with_suffix(".csv.part")
        self.content = b"1,0\n2,33\n"

    def test_existing(self):
        """Исправная копия не требует HTTP."""
        self.dest.write_bytes(self.content)
        with patch.object(urfd, "urlopen") as http:
            data, sha, source = urfd.obtain(self.dest, urfd.synchronization, False, {})
        self.assertEqual((data, sha, source), ({1: 0, 2: 33}, urfd.digest(self.dest), "кэш"))
        http.assert_not_called()

    def test_resume(self):
        """HTTP 206 дописывает ровно оставшуюся часть файла."""
        self.part.write_bytes(self.content[:4])
        response = Reply(self.content[4:], 206, **{"Content-Range": "bytes 4-8/9"})
        with patch.object(urfd, "urlopen", return_value=response) as http:
            urfd.obtain(self.dest, urfd.synchronization, False, {})
        self.assertEqual(http.call_args.args[0].get_header("Range"), "bytes=4-")
        self.assertEqual(self.dest.read_bytes(), self.content)
        self.assertFalse(self.part.exists())

    def test_no_range(self):
        """HTTP 200 при отсутствии поддержки Range перезаписывает неполную копию."""
        self.part.write_bytes(self.content[:4])
        with patch.object(urfd, "urlopen", return_value=Reply(self.content)):
            urfd.obtain(self.dest, urfd.synchronization, False, {})
        self.assertEqual(self.dest.read_bytes(), self.content)

    def test_invalid_times(self):
        """Повтор времени и пропуск номеров отклоняются."""
        for invalid in [b"1,0\n2,0\n", b"1,0\n3,33\n"]:
            self.dest.write_bytes(invalid)
            with self.assertRaises(ValueError):
                urfd.synchronization(self.dest)

    def test_partial_timeline(self):
        """Для adl-37 из 350 кадров в расчёт входят ровно 330 с опубликованным временем."""
        (self.base / "raw").mkdir()
        (self.base / "raw" / "adl-37-cam0-rgb.zip").touch()
        frames = set(range(1, 351))
        times = {i: (i-1)*32 for i in range(1, 331)}
        labels = {i: (0 if i > 330 else -1) for i in frames}
        files = [Path(f"adl-37-cam0-rgb-{n:03}.png") for n in frames]
        returns = [(times, "a", "тест"), ((frames, "640×480", 0), "b", "тест")]
        with patch.object(urfd, "DATA", self.base), patch.object(Path, "glob", return_value=files), \
                patch.object(urfd, "obtain", side_effect=returns), patch("builtins.print"):
            result, _ = urfd.sequence("adl-37", labels, True, {})
        self.assertEqual(result["end_ms"], times[330])
        self.assertEqual(result["timed_frames"], 330)
        self.assertEqual(result["rgb_without_time"], 20)
        self.assertIsNone(result["first_transition_ms"])

    def test_corrupt(self):
        """Испорченный архив отвергается до распаковки."""
        self.dest.write_bytes(b"not-a-zip")
        (self.base / "processed").mkdir()
        with patch.object(urfd, "DATA", self.base), self.assertRaises(zipfile.BadZipFile):
            urfd.unpack(self.dest, "fall-01")

    def test_wrong_entry(self):
        """Неожиданное имя в архиве отвергается."""
        (self.base / "processed").mkdir()
        with zipfile.ZipFile(self.dest, "w") as archive:
            archive.writestr("unknown.png", b"invalid")
        with patch.object(urfd, "DATA", self.base), self.assertRaises(ValueError):
            urfd.unpack(self.dest, "fall-01")


if __name__ == "__main__":
    unittest.main(verbosity=2)
