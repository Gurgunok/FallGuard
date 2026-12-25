"""Настоящее окно Tk с подставным источником. Сетевой обмен отключён."""

import sys
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from app import App, Journal
from pipeline import demo
from views import image_for, MODES


class UserInterface(unittest.TestCase):
    def setUp(self):
        try:
            self.window = tk.Tk()
        except tk.TclError:
            self.skipTest("Графическая сессия недоступна")
        self.db = Journal(":memory:", simulation=True)
        self.ui = App(self.window, self.db)
        self.window.update()

    def tearDown(self):
        self.ui.close()
        self.db.close()

    def wait(self, test):
        end = time.monotonic()+15
        while not test():
            self.assertLess(time.monotonic(), end)
            self.window.update()
            time.sleep(.005)

    def test_privacy(self):
        frame = next(demo())
        self.assertIs(image_for(frame, MODES[1]), frame.frame)
        self.assertIs(image_for(frame, MODES[2]), frame.original)
        self.assertIs(image_for(frame, MODES[0]), frame.skeleton)
        frame.skeleton = None
        self.assertIsNone(image_for(frame, MODES[0]))

    def test_camera_opt_in_failure_restart(self):
        calls, closed = [], []
        def fake(index, stop):
            calls.append(index)
            try:
                for frame in demo():
                    yield frame
                    if frame.event == "alert":
                        raise RuntimeError("Тестовый обрыв")
            finally:
                closed.append(index)
        with patch("camera.live", new=fake):
            self.ui.prepare_camera()
            self.window.update()
            self.assertEqual(calls, [])
            self.ui.camera_index.set("3")
            self.ui.begin.invoke()
            self.wait(lambda: self.ui.stream is None)
            self.assertEqual(self.ui.exit_code, 1)
            self.assertIsNone(self.ui.last_item)
            row, = self.db.entries()
            self.assertEqual((row["state"], row["delivery"]), ("alert", "Имитация"))
            self.ui.reconnect.invoke()
            self.wait(lambda: len(calls) == 2)
            self.ui.halt.invoke()
            self.wait(lambda: len(closed) == 2)
            self.assertEqual(calls, [3, 3])
            self.assertEqual(len(self.db.entries()), 1)

    def test_mock_notification(self):
        self.ui.navigate(6)
        self.ui.telegram()
        self.window.update()
        def find(parent):
            for widget in parent.winfo_children():
                if isinstance(widget, tk.Button) and widget["text"] == "Проверить локально без отправки":
                    widget.invoke()
                    return True
                if find(widget):
                    return True
            return False
        self.assertTrue(find(self.ui.wizard))
        self.ui.wizard.destroy()
        self.ui._refresh_journal()
        self.ui.navigate(1)
        self.ui.controller.decide("ack")
        row, = self.db.entries()
        self.assertEqual((row["mark"], row["delivery"]), ("ack", "Имитация"))
        self.ui.controller.decide("resolved")
        self.assertEqual(self.db.stats()["resolved"], 1)
        self.ui.controller.status.set("Помощь оказана")
        self.ui.controller.filter()
        self.assertEqual(len(self.ui.controller.rows), 1)


if __name__ == "__main__":
    unittest.main()
