"""Элементы Qt V4.2: проверки обеих тем, клавиатуры и временной привязки без системного буфера."""

from datetime import datetime, timedelta, timezone
import gc
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from main_window import application, arguments, Window
from design import Combo, ChoiceDelegate
from ui_notify import PairCommand
from ui_monitor import elapsed


class Buffer:
    def __init__(self):
        self.data=""
        self.cleared=0

    def text(self):
        return self.data

    def setText(self,value):
        self.data=value

    def clear(self):
        self.cleared+=1
        self.data=""


def contrast(a,b):
    def luminance(c):
        def linear(x):
            return x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4
        return sum(linear(v/255)*k for v,k in zip(QColor(c).getRgb(),(.2126,.7152,.0722)))
    x,y=sorted((luminance(a),luminance(b)))
    return (y+.05)/(x+.05)


class TestVisuals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gc.collect()
        cls.qt=application()
        cls.qt.setProperty("reducedMotion",True)

    def test_dummy_copy_button_keyboard_and_expiry(self):
        clock=[1.]
        buffer=Buffer()
        with patch.object(QApplication,"clipboard",side_effect=AssertionError):
            box=PairCommand(buffer,lambda:clock[0])
            box.setAttribute(Qt.WA_DontShowOnScreen,True)
            box.expose("Проверочная строка",301.)
            self.assertTrue(box.field.isReadOnly())
            box.button.click()
            self.assertTrue(buffer.text()==box.field.text())
            self.assertEqual(box.button.text(),"Скопировано")
            buffer.clear()
            box.field.setSelection(0,2)
            QTest.keyClick(box.field,Qt.Key_C,Qt.ControlModifier)
            self.assertTrue(buffer.text()==box.field.text())
            clock[0]=301
            box.tick()
            self.assertFalse(box.button.isEnabled())
            self.assertFalse(buffer.text())
            self.assertFalse(box.field.text())
            box.close()

    def test_cancel_does_not_replace_changed_buffer(self):
        clock=[0.]
        buffer=Buffer()
        with patch.object(QApplication,"clipboard",side_effect=AssertionError):
            box=PairCommand(buffer,lambda:clock[0])
            box.setAttribute(Qt.WA_DontShowOnScreen,True)
            box.expose("Одноразовый образец",60.)
            box.button.click()
            buffer.setText("Ввод пользователя")
            box.revoke()
            self.assertFalse(box.button.isEnabled())
            clock[0]=90.
            box.tick()
            self.assertEqual(buffer.cleared,0)
            self.assertTrue(buffer.text()=="Ввод пользователя")
            box.close()

    def test_elapsed_uses_source_time_and_prior_sessions(self):
        creation=datetime(2026,1,1,tzinfo=timezone.utc)
        record={"run_id":117,"first_ms":114108,"created":creation.isoformat()}
        self.assertEqual(elapsed(record,SimpleNamespace(run_id=117,current_ms=272838)),
                         "2 мин 38 с назад")
        self.assertEqual(elapsed(record,SimpleNamespace(run_id=117,current_ms=42000)),
                         "дальше по записи")
        self.assertEqual(elapsed(record,None,creation+timedelta(seconds=150)),
                         "2 мин 30 с назад")

    def test_contrast_for_all_states(self):
        for theme in (True,False):
            for active in (True,False):
                for selected in (False,True):
                    for hover in (False,True):
                        self.assertGreaterEqual(contrast(*ChoiceDelegate.colors(theme,active,selected,hover)),4.5)

    def test_popup_keyboard_and_bounds(self):
        for dark in (True,False):
            c=Combo({"p":"Только скелет","v":"Видео","o":"Видео и скелет"},dark)
            try:
                c.resize(160,38)
                area=self.qt.primaryScreen().availableGeometry()
                c.move(area.right()-170,area.bottom()-78)
                c.show()
                QTest.qWait(120)
                c.showPopup()
                QTest.qWait(350)
                view=c.view()
                self.assertTrue(view.isVisible())
                for widget in (view,view.viewport()):
                    p=widget.palette()
                    for group in (QPalette.Active,QPalette.Inactive,QPalette.Disabled):
                        for bg,fg in ((QPalette.Base,QPalette.Text),(QPalette.Highlight,QPalette.HighlightedText)):
                            self.assertGreaterEqual(contrast(p.color(group,bg),p.color(group,fg)),4.5)
                self.assertTrue(area.contains(view.window().frameGeometry()))
                self.assertTrue(view.viewport().rect().contains(view.visualRect(c.model().index(2,0))))
                QTest.keyClick(view,Qt.Key_Down)
                QTest.keyClick(view,Qt.Key_Return)
                QTest.qWait(100)
                self.assertEqual(c.currentData(),"v")
                c.model().item(1).setEnabled(False)
                c.choose("p")
                c.showPopup()
                QTest.qWait(240)
                QTest.keyClick(view,Qt.Key_Down)
                QTest.keyClick(view,Qt.Key_Return)
                self.assertEqual(c.currentData(),"o")
            finally:
                c.hidePopup()
                c.close()


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=application()
        cls.qt.setProperty("reducedMotion",True)

    def setUp(self):
        self.w=Window(arguments(["--db",":memory:"]))
        self.w.setAttribute(Qt.WA_DontShowOnScreen,True)
        self.w.show()
        self.wait(lambda:self.w.ready)

    def wait(self,condition):
        end=time.monotonic()+15
        while not condition():
            if time.monotonic()>end:
                self.fail("Истекло ожидание события")
            self.qt.processEvents()
            time.sleep(.007)
        self.qt.processEvents()

    def tearDown(self):
        self.w.close()
        self.w.jobs.database.join(timeout=10)
        self.qt.processEvents()
        self.w.deleteLater()

    def test_manual_index_and_verified_id(self):
        w=self.w
        page=w.pages[4]
        from camera import DeviceName
        w.go(4)
        self.assertTrue(page.options.isHidden())
        with patch.object(w,"begin") as begin,patch("camera.live",side_effect=AssertionError):
            page.populate(["Устройство без привязки"])
            page.start.click()
            begin.assert_not_called()
            self.assertFalse(page.auto.isEnabled())
            page.index.setText("2")
            page.start.click()
            self.assertEqual(begin.call_args.args,("camera",2))
            self.assertFalse(begin.call_args.kwargs["auto_reconnect"])
            page.populate([DeviceName("Проверка",4,"учебный-ключ",700)])
            page.choice.setCurrentIndex(1)
            page.select()
            self.assertTrue(page.auto.isEnabled())
            self.assertFalse(page.auto.isChecked())
            page.auto.click()
            page.start.click()
            self.assertEqual(begin.call_args.args,("camera",4))
            self.assertTrue(begin.call_args.kwargs["auto_reconnect"])
            self.assertEqual(begin.call_args.kwargs["device_id"],"учебный-ключ")

    def test_pending_is_separate_from_posture_and_history(self):
        w=self.w
        def alarm(db):
            run=db.start("Первый источник",origin="test")
            key=db.record(run,SimpleNamespace(ms=240,event="alert",incident=1))
            db.record(run,SimpleNamespace(ms=4900,event="recovered",incident=1))
            return key
        k=w.jobs.sql(alarm).result(timeout=8)
        w.refresh()
        self.wait(lambda:w.banner.row is not None)
        self.assertTrue(w.banner.isVisible())
        self.assertEqual(w.banner.row["id"],k)
        self.assertIsNone(w.monitor.record)
        self.assertIsNone(w.monitor.video.border)
        w.history(k)
        self.wait(lambda:w.pages[10].snapshot is not None)
        self.assertEqual(w.pages[10].row["state"],"recovered")
        self.assertTrue(w.banner.isVisible())
        w.banner.why.click()
        self.wait(lambda:w.reason.resolved)
        self.assertIn("недоступны",w.reason.body.toPlainText())
        w.reason.close()
        w.mark(k,"ack")
        self.wait(lambda:w.banner.isHidden())

    def test_camera_gap_hides_stale_image(self):
        w=self.w
        from pipeline import demo
        from ui_jobs import Session
        test=Session(w.jobs,"camera",0)
        w.session=test
        w.monitor.set_source(test)
        item=next(demo())
        packet=SimpleNamespace(item=item,index=1,n=10,known=1,recent_known=1,recent_n=3,
                               duration=0,total=0,fps=15.,actions=[])
        w.monitor.present(packet)
        sig=w.monitor.signals
        self.assertEqual(sig.session_counts,(1,10))
        self.assertEqual(sig.recent_counts,(1,3))
        self.assertEqual(sig.quality,1.)
        self.assertIsNotNone(w.monitor.video.img)
        w.monitor.connection("gap",1.3)
        self.assertTrue(w.monitor.stale)
        self.assertIsNone(w.monitor.video.img)
        self.assertIsNone(sig.quality)
        w.monitor.connection("disconnected",5.2)
        self.assertEqual(w.monitor.state_text,"Наблюдение прервано")
        self.assertIsNone(w.monitor.video.img)
        self.assertFalse(w.rows)
        w.stop_camera()

    def test_application_combo_audit(self):
        for selector in self.w.findChildren(Combo):
            self.assertIsInstance(selector.view().itemDelegate(),ChoiceDelegate)
            self.assertEqual(selector.view().viewport().objectName(),"choiceSurface")
        self.assertGreaterEqual(len(self.w.findChildren(Combo)),10)
