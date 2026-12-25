"""Регрессии FallGuard Qt. SQLite в памяти, сетевые вызовы и физический доступ исключены."""

from pathlib import Path
import gc
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from PySide6.QtCore import Qt, QRectF
from PySide6.QtTest import QTest
from app_v4 import Window, application, arguments
from ui_monitor import image_for, fitted
from pipeline import demo


class InterfaceV4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # После испытаний Tk удаляем отложенные объекты Tcl в создавшем их потоке.
        gc.collect()
        cls.qt=application()
        cls.qt.setProperty("reducedMotion",True)

    def setUp(self):
        self.window=Window(arguments(["--db",":memory:"]))
        self.window.setAttribute(Qt.WA_DontShowOnScreen,True)
        self.window.show()
        self.wait(lambda:self.window.ready)

    def tearDown(self):
        self.window.close()
        self.window.jobs.database.join(timeout=10)
        self.assertFalse(self.window.jobs.database.is_alive())
        self.qt.processEvents()
        self.window.deleteLater()

    def wait(self,fn):
        deadline=time.monotonic()+15
        while not fn():
            self.assertLess(time.monotonic(),deadline,"Нет ответа окна")
            self.qt.processEvents()
            time.sleep(.007)
        self.qt.processEvents()

    def test_idle_sources_and_privacy(self):
        w=self.window
        self.assertIsNone(w.session)
        self.assertEqual(w.index,0)
        self.assertEqual(w.monitor.mode,"privacy")
        self.assertIsNone(w.monitor.video.img)
        with patch("camera.live") as source, patch("camera.devices",return_value=["Устройство для проверки"]) as names:
            w.go(4)
            self.assertFalse(source.called)
            self.assertFalse(names.called)
            w.pages[4].scan.click()
            self.wait(lambda:w.pages[4].scan.isEnabled())
            self.assertIn("Устройство",w.pages[4].devices.text())
            self.assertFalse(source.called)
        self.assertTrue(w.jobs.simulation)
        self.assertFalse(w.pages[5].token.isEnabled())

    def test_missing_data_has_no_camera_image(self):
        item=next(demo())
        self.assertIs(image_for(item,"privacy"),item.skeleton)
        self.assertIs(image_for(item,"overlay"),item.frame)
        self.assertIs(image_for(item,"original"),item.original)
        item.skeleton=None
        self.assertIsNone(image_for(item,"privacy"))
        for source in ((640,480),(720,1280),(1920,1080)):
            rect=fitted(QRectF(0,0,1051,516),*source)
            self.assertAlmostEqual(rect.width()/rect.height(),source[0]/source[1])

    def test_break_after_signal_and_reconnect(self):
        w=self.window
        opened,closed=[],[]
        def source(index,stop):
            opened.append(index)
            try:
                for r in demo():
                    if stop.is_set():
                        return
                    yield r
                    if r.event=="alert":
                        raise RuntimeError("Имитирован обрыв")
            finally:
                closed.append(index)
        with patch("camera.live",new=source):
            w.go(4)
            w.pages[4].index.setText("2")
            w.pages[4].start.click()
            self.wait(lambda:w.monitor.state_text=="Недоступен" and bool(w.rows))
            self.assertEqual(len(w.rows),1)
            row=w.rows[0]
            self.assertEqual((row["origin"],row["state"],row["lifecycle"]),("test","alert","open"))
            self.assertIsNone(w.monitor.video.img)
            w.go(4)
            w.pages[4].retry.click()
            self.wait(lambda:len(opened)==2)
            w.stop_camera()
            self.wait(lambda:len(closed)==2)
            self.assertEqual(opened,[2,2])
            self.assertIsNone(w.session)

    def test_recovery_keeps_incident(self):
        w=self.window
        # В обычном режиме не закрывать окно после завершения тестовой последовательности.
        w.begin("synthetic",None)
        w.session.check=True
        self.wait(lambda:bool(w.rows) and w.rows[0]["state"]=="recovered")
        self.assertEqual(len(w.rows),1)
        self.assertEqual(w.rows[0]["lifecycle"],"open")
        self.assertTrue(w.monitor.signals.ack.isVisible())
        self.assertTrue(w.monitor.signals.reject.isVisible())
        w.monitor.signals.ack.click()
        self.wait(lambda:w.rows[0]["mark"]=="ack")
        w.history(w.rows[0]["id"])
        self.wait(lambda:w.pages[10].snapshot is not None)
        self.assertEqual(len(w.pages[10].snapshot[1]),4)

    def test_local_test_and_filters(self):
        w=self.window
        w.go(5)
        with patch("telegram_api.environment",side_effect=AssertionError), patch("telegram_api.TelegramAPI.call",side_effect=AssertionError):
            w.pages[5].local.click()
            self.wait(lambda:len(w.rows)==1)
            w.go(1)
            history=w.pages[1]
            history.orig.choose("test")
            self.wait(lambda:history.key is not None)
            self.assertEqual(w.rows[0]["delivery"],"Имитация")
            history.mark("false")
            self.wait(lambda:w.rows[0]["mark"]=="false")
            w.go(2)
            self.wait(lambda:bool(w.pages[2].overview.stats))
            self.assertEqual(w.pages[2].overview.stats[0]["total"],0)
            w.pages[2].origin.choose("test")
            self.wait(lambda:w.pages[2].overview.stats[0]["false"]==1)

    def test_invalid_file(self):
        self.window.begin("upload",Path("несуществующий-пример-qt.mp4"))
        self.wait(lambda:self.window.monitor.state_text=="Недоступен")
        self.assertIsNone(self.window.monitor.video.img)
        self.assertFalse(self.window.rows)


if __name__=="__main__":
    unittest.main()
