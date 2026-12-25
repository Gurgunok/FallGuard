"""Проверка локального хранения на синтетических событиях, без видео."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from journal import Journal


def event(code, ms, incident=1):
    return SimpleNamespace(event=code, ms=ms, incident=incident)


class TestJournal(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "evidence" / "ui"
        root.mkdir(parents=True, exist_ok=True)
        tmp = TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "база.sqlite3"
        self.log = Journal(self.path)
        self.addCleanup(self.log.close)
        self.run_id = self.log.start(Path("видео") / "пример.mp4")

    def test_followups_and_marks(self):
        self.assertIsNone(self.log.record(self.run_id, event(None, 0)))
        key = self.log.record(self.run_id, event("alert", 1234))
        self.log.mark(key, "ack")
        self.log.mark(key, "ack")
        self.log.record(self.run_id, event("alert", 1300))
        self.log.record(self.run_id, event("inactive", 4321))
        self.log.mark(key, "false")
        self.log.record(self.run_id, event("recovered", 5678))
        with Journal(self.path) as reopened:
            row, = reopened.entries()
            self.assertEqual(row["source"], "пример.mp4")
            self.assertEqual((row["first_ms"], row["last_ms"]), (1234, 5678))
            self.assertEqual((row["mark"], row["state"]), ("false", "recovered"))
            self.assertEqual(
                [(r["code"], r["video_ms"]) for r in reopened.history(key)],
                [("alert", 1234), ("ack", None), ("inactive", 4321),
                 ("false", None), ("recovered", 5678)]
            )

    def test_second_incident_and_replay(self):
        self.log.record(self.run_id, event("alert", 100))
        self.log.record(self.run_id, event("recovered", 765))
        self.log.record(self.run_id, event("alert", 1500, 2))
        self.log.record(self.log.start("пример.mp4"), event("alert", 100))
        self.assertEqual(len(self.log.entries()), 3)

    def test_invalid_update_rejected(self):
        with self.assertRaises(ValueError):
            self.log.record(self.run_id, event("inactive", 50))
        key = self.log.record(self.run_id, event("alert", 1000))
        with self.assertRaises(ValueError):
            self.log.record(self.run_id, event("recovered", 999))
        with self.assertRaises(ValueError):
            self.log.mark(key, "другое")
        self.assertEqual(len(self.log.history(key)), 1)


if __name__ == "__main__":
    unittest.main()
