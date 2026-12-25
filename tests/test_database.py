"""Миграция именно со схемы первой версии. Все данные тестовые."""
import csv
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from types import SimpleNamespace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from journal import Journal


class TestDatabase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "old.db"
        c = sqlite3.connect(self.path)
        c.executescript("""
            CREATE TABLE runs(id INTEGER PRIMARY KEY, source TEXT NOT NULL, started TEXT NOT NULL);
            CREATE TABLE incidents(id INTEGER PRIMARY KEY,run_id INTEGER NOT NULL REFERENCES runs(id),
                local_id INTEGER NOT NULL, first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL,
                state TEXT NOT NULL, mark TEXT, created TEXT NOT NULL, UNIQUE(run_id,local_id));
            CREATE TABLE history(id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL REFERENCES incidents(id),
                code TEXT NOT NULL, video_ms INTEGER, created TEXT NOT NULL);
            INSERT INTO runs VALUES(11,'Пример','2026-10-10');
            INSERT INTO incidents VALUES(3,11,1,87,87,'alert',NULL,'2026-10-10');
            INSERT INTO history VALUES(5,3,'alert',87,'2026-10-10');
        """)
        c.close()

    def test_upgrade_idempotent(self):
        """Старые ключи и данные сохраняются. Повторный запуск не размножает справочники."""
        for _ in range(2):
            with Journal(self.path, simulation=True) as db:
                self.assertEqual(db.db.execute("PRAGMA user_version").fetchone()[0], 3)
                self.assertEqual(db.db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(len(db.directory("monitored_persons")), 1)
                self.assertEqual(len(db.directory("responsible_contacts")), 1)
                self.assertEqual(db.entries()[0]["id"], 3)
                self.assertEqual(db.history(3)[0]["id"], 5)
                self.assertEqual(db.history(3)[0]["video_ms"], 87)
                self.assertEqual(db.notifications(3), [])

    def test_rollback(self):
        """Конфликт имён таблиц при миграции не оставляет частичной схемы."""
        c = sqlite3.connect(self.path)
        c.execute("CREATE TABLE cameras(id INTEGER)")
        c.close()
        with self.assertRaises(sqlite3.OperationalError):
            Journal(self.path, simulation=True)
        c = sqlite3.connect(self.path)
        self.addCleanup(c.close)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM history").fetchone()[0], 1)
        self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='responsible_contacts'").fetchone())

    def test_filter_mark_stats_export(self):
        """Фильтры и экспорт учитывают выбранную дату. CSV экранирует имена с '='."""
        with Journal(self.path, simulation=True) as db:
            run = db.start("=2+2.mp4")
            key = db.record(run, SimpleNamespace(event="alert", incident=1, ms=50))
            db.mark(key, "ack")
            db.record(run, SimpleNamespace(event="recovered", incident=1, ms=900))
            db.mark(key, "resolved")
            self.assertEqual(db.entries("2026-10-10", "open")[0]["id"], 3)
            self.assertEqual(db.entries(status="resolved")[0]["id"], key)
            self.assertEqual(db.entries(status="recovered")[0]["id"], key)
            self.assertEqual(db.stats(), dict(total=2, open=1, ack=0, false=0, resolved=1, recovered=1))
            self.assertEqual([x["code"] for x in db.history(key)], ["alert", "ack", "recovered", "resolved"])
            self.assertEqual([x["code"] for x in db.notifications(key)], ["alert", "recovered"])
            path = self.path.with_suffix(".csv")
            self.assertEqual(db.export_csv(path, status="resolved"), 1)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                row, = csv.DictReader(stream, delimiter=";")
            self.assertEqual(row["Источник"], "'=2+2.mp4")
            self.assertEqual(row["Уведомление"], "Имитация")
            self.assertEqual(row["Решение"], "Помощь оказана")
            with self.assertRaises(ValueError):
                db.export_csv(self.path)

    def test_foreign_keys_and_indexes(self):
        """Ссылочная целостность, повторный индекс камеры и недоступный справочник."""
        with Journal(self.path, simulation=True) as db:
            for i in [3, 3]:
                db.start("Камера", camera_index=i)
            self.assertEqual(len(db.directory("cameras")), 2)
            with self.assertRaises(sqlite3.IntegrityError):
                db.db.execute("INSERT INTO history(incident_id,code,created) VALUES(999,'ack','')")
            db.db.rollback()
            with self.assertRaises(ValueError):
                db.directory("settings")
            with self.assertRaises(ValueError):
                db.start("Камера", camera_index=-1)


if __name__ == "__main__":
    unittest.main()
