"""Сценарии оператора в штатном окне. Без захвата, сети и постоянной базы."""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import Qt
from main_window import Window, application, arguments
from pipeline import demo
from ui_monitor import image_for


class OperatorWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = application()
        cls.qt.setProperty("reducedMotion", True)

    def setUp(self):
        for target in ("camera.devices", "telegram_api.TelegramAPI.call",
                       "telegram_api.environment", "telegram_api.WindowsVault.load"):
            guard = patch(target, side_effect=AssertionError("Внешний доступ запрещён"))
            self.addCleanup(guard.stop)
            self.addCleanup(guard.start().assert_not_called)
        self.window = Window(arguments(["--db", ":memory:"]))
        self.window.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.window.show()
        self.wait(lambda: self.window.ready)
        self.assertTrue(self.window.jobs.simulation)

    def wait(self, ready):
        end = time.monotonic() + 15
        while not ready():
            self.assertLess(time.monotonic(), end)
            self.qt.processEvents()
            time.sleep(.005)
        self.qt.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.jobs.database.join(10)
        self.assertFalse(self.window.jobs.database.is_alive())
        self.window.deleteLater()
        self.qt.processEvents()

    def test_privacy(self):
        frame = next(demo())
        self.assertEqual(self.window.monitor.mode, "privacy")
        for mode, expected in (("overlay", frame.frame), ("original", frame.original),
                               ("privacy", frame.skeleton)):
            self.window.set_mode(mode)
            self.assertIs(image_for(frame, self.window.monitor.mode), expected)
        frame.skeleton = None
        self.assertIsNone(image_for(frame, "privacy"))

    def test_camera_opt_in_failure_restart(self):
        calls, closed = [], []

        def fake(index, stop):
            calls.append(index)
            try:
                if len(calls) == 2:
                    stop.wait(10)
                    return
                for frame in demo():
                    yield frame
                    if frame.event == "alert":
                        raise RuntimeError("Тестовый обрыв")
            finally:
                closed.append(index)

        w = self.window
        with patch("camera.live", new=fake):
            w.go(4)
            self.qt.processEvents()
            self.assertEqual(calls, [])
            page = w.pages[4]
            page.index.setText("3")
            page.timeout.setText("1")
            page.start.click()
            self.wait(lambda: w.monitor.state_text == "Недоступен" and bool(w.rows))
            self.assertEqual(w.exit_code, 1)
            self.assertIsNone(w.monitor.video.img)
            row, = w.rows
            self.assertEqual((row["state"], row["delivery"]), ("alert", "Имитация"))
            w.go(4)
            page.retry.click()
            self.wait(lambda: len(calls) == 2)
            w.stop_camera()
            self.wait(lambda: len(closed) == 2)
            self.assertEqual(calls, [3, 3])
            self.assertEqual(closed, [3, 3])
            self.assertEqual(len(w.rows), 1)
            self.assertIsNone(w.session)

    def test_mock_notification(self):
        w = self.window
        w.go(5)
        w.pages[5].local.click()
        self.wait(lambda: len(w.rows) == 1)
        w.go(1)
        history = w.pages[1]
        history.orig.choose("test")
        self.wait(lambda: history.key is not None)
        commands = dict(history.commands)
        commands["ack"].click()
        self.wait(lambda: w.rows[0]["mark"] == "ack")
        self.assertEqual(w.rows[0]["delivery"], "Имитация")
        commands["resolved"].click()
        self.wait(lambda: w.rows[0]["mark"] == "resolved")
        self.assertEqual(w.jobs.sql(lambda j: j.stats()["resolved"]).result(5), 1)
        history.status.choose("resolved")
        self.wait(lambda: history.rows is not None and history.applied[1] == "resolved")
        self.assertEqual(history.table.count(), 1)
        self.assertEqual(history.rows[0]["mark"], "resolved")
