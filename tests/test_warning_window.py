"""Проверка настоящих обработчиков Qt. БД в памяти, тестовые координаты, без съёмки и сети."""

from pathlib import Path
import gc
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from main_window import Window,application,arguments
from continuity import Observations
from design import GOLD,GRAY,PHASE
from skeleton import render
from ui_monitor import observation,low_only,low_progress
from ui_jobs import Session
from ui_pages import environment_report


def event(name,ms):
    return SimpleNamespace(event=name,incident=1,ms=ms,low_ms=30000,
                           low_demo=False,low_threshold_ms=30000,diagnostic=None)


def coordinates():
    a=np.zeros((33,3),float)
    for k,x,y in [(0,400,225),(11,360,198),(12,360,248),(23,260,201),
                  (24,260,245),(25,195,210),(26,195,236),(27,120,210),(28,120,236)]:
        a[k]=(x,y,.95)
    return a


def phase_sample(**data):
    values=dict(phase="normal",pose=object(),trusted=True,risk_pending=True,event=None,ms=7800)
    return SimpleNamespace(**(values|data))


class VisibleRisk(unittest.TestCase):
    def test_pending_never_gives_normal_message(self):
        row={"mark":None,"first_ms":1750,"state":"alert","last_ms":1750}
        phase,text=observation(phase_sample(),row)
        self.assertEqual(phase,"warning")
        self.assertIn("проверки",text)
        self.assertNotIn("Обычная активность",text)
        self.assertEqual(observation(phase_sample(ms=800,risk_pending=False),row)[0],"normal")
        recovered=row|dict(state="recovered",last_ms=7800)
        self.assertEqual(observation(phase_sample(event="recovered",risk_pending=False),recovered)[0],"recovery")

    def test_unreliable_measurement_has_priority(self):
        item=phase_sample(pose=None,trusted=False,phase="normal")
        phase,text=observation(item,None)
        self.assertEqual((phase,text),("unknown","Недостаточно данных"))
        self.assertEqual(PHASE[phase],GRAY)
        self.assertEqual(observation(phase_sample(phase="outside",pose=None),None)[0],"outside")

    def test_duration_uses_source_data(self):
        item=phase_sample(phase="prolonged",low_ms=12650,low_threshold_ms=30000,low_demo=False)
        self.assertIn("30 с",low_progress(item))
        self.assertEqual(PHASE[observation(item,None)[0]],GOLD)
        item.low_demo=True
        item.low_threshold_ms=5000
        self.assertIn("Демо 5 с",low_progress(item))


class WarningWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        gc.collect()
        cls.qt=application()
        cls.qt.setProperty("reducedMotion",True)

    def setUp(self):
        for target in ("camera.live","camera.devices","telegram_api.TelegramAPI.call",
                       "telegram_api.environment","telegram_api.WindowsVault.load"):
            mock=patch(target,side_effect=AssertionError("Внешнее подключение запрещено"))
            self.addCleanup(mock.stop)
            self.addCleanup(mock.start().assert_not_called)
        self.window=Window(arguments(["--db",":memory:"]))
        self.window.setAttribute(Qt.WA_DontShowOnScreen,True)
        self.window.resize(1280,720)
        self.window.show()
        self.wait(lambda:self.window.ready)

    def wait(self,condition):
        end=time.monotonic()+15
        while not condition():
            if time.monotonic()>end:
                self.fail("Окно не достигло ожидаемого состояния")
            self.qt.processEvents()
            time.sleep(.007)
        self.qt.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.jobs.database.join(timeout=12)
        self.assertFalse(self.window.jobs.database.is_alive())
        self.qt.processEvents()
        self.window.deleteLater()

    def configure(self):
        w=self.window
        w.go(6)
        controls=w.pages[6].low_options
        self.wait(lambda:controls.loaded)
        self.assertEqual(controls.seconds.text(),"30")
        controls.demo.click()
        controls.apply.click()
        self.wait(lambda:not controls.busy)
        return w.jobs.sql(lambda db:db.low_options()).result(timeout=5)

    def test_demo_settings_and_delivery_off(self):
        selected=self.configure()
        self.assertEqual(selected,dict(seconds=30,demo=True,outbound=False))
        w=self.window
        w.go(5)
        self.wait(lambda:"5 с" in w.pages[5].low_hint.text())
        self.assertFalse(w.pages[5].low.isEnabled())
        self.assertFalse(w.pages[5].low.isChecked())
        w.go(6)
        c=w.pages[6].low_options
        c.demo.click()
        c.seconds.setText("9")
        c.apply.click()
        self.assertIn("10 до 300",c.status.text())
        c.seconds.setText("45")
        c.apply.click()
        self.wait(lambda:not c.busy)
        self.assertEqual(w.jobs.sql(lambda db:db.low_options()).result(timeout=5),
                         dict(seconds=45,demo=False,outbound=False))

    def test_camera_token_carries_selected_threshold(self):
        self.configure()
        w=self.window
        def fake(index,stop):
            self.options=stop.low_options.copy()
            d=Observations(low_options=self.options)
            coords=coordinates()
            pts={k:tuple(v) for k,v in enumerate(coords) if v[2]}
            for i,t in enumerate(range(0,5100,100)):
                if stop.is_set():
                    return
                r=d.step(t,coords)
                r.index=i+1
                yield render(r,np.zeros((480,640,3),np.uint8),pts,d.active)
            stop.wait(10)
        with patch("camera.live",new=fake):
            w.begin("camera",0)
            self.wait(lambda:bool(w.banner.row))
            try:
                self.assertTrue(self.options["demo"])
                self.assertEqual(w.session.low_warnings,1)
                self.assertEqual(w.session.alarms,0)
                self.assertTrue(low_only(w.banner.row))
                self.assertEqual(w.banner.row["first_ms"],5000)
                self.assertEqual(w.banner.row["delivery"],"Имитация")
                self.assertEqual(w.monitor.timeline.low_times,{5000})
                self.assertEqual(w.rail.hot.kind,"caution")
            finally:
                w.stop_camera()

    def test_file_options_not_wall_clock(self):
        self.configure()
        w=self.window
        a=coordinates()
        pts={i:tuple(x) for i,x in enumerate(a) if x[2]}
        def frames(path):
            for i in range(55):
                yield i+1,100*i,np.zeros((24,32,3),np.uint8)
        with patch("playback._probe",return_value=(55,5400,0)),patch("media.video",frames), \
             patch("pipeline.Engine") as engine,patch("pipeline.policy",return_value={"mode":"v2"}):
            engine.return_value.__enter__.return_value.return_value=pts
            w.monitor.speed.choose(4.)
            w.begin("upload",Path(__file__))
            self.wait(lambda:w.session.finished)
            self.wait(lambda:bool(w.banner.row))
            self.assertEqual(w.session.speed,4.)
            self.assertEqual(w.banner.row["first_ms"],5000)
            self.assertEqual(w.banner.row["low_ms"],5000)
            self.assertEqual(w.session.alarms,0)

    def test_review_analytics_and_escalation(self):
        w=self.window
        def initial(db):
            run=db.start("Учебный источник",origin="synthetic")
            key=db.record(run,event("low",30000))
            return run,key
        run,key=w.jobs.sql(initial).result(timeout=5)
        w.refresh()
        self.wait(lambda:bool(w.banner.row))
        self.assertTrue(low_only(w.banner.row))
        w.history(key)
        self.wait(lambda:w.pages[10].snapshot is not None)
        self.assertIn("Предупреждение",w.pages[10].title.text())
        w.go(2)
        stats=w.pages[2]
        stats.origin.choose("synthetic")
        self.wait(lambda:stats.overview.stats and stats.overview.stats[0]["low"]==1)
        self.assertEqual(stats.overview.stats[0]["falls"],0)
        w.mark(key,"ack")
        self.wait(w.banner.isHidden)
        new=w.jobs.sql(lambda db:db.record(run,event("alert",31400))).result(timeout=5)
        self.assertEqual(key,new)
        w.refresh()
        self.wait(lambda:not w.banner.isHidden() and w.banner.row["kind"]=="alert")
        self.wait(lambda:stats.overview.stats[0]["falls"]==1)
        self.assertEqual(stats.overview.stats[0]["low"],0)
        self.assertEqual(w.rail.hot.kind,"danger")
        self.assertIsNone(w.banner.row["mark"])
        self.assertEqual(len(w.rows),1)

    def test_low_after_fall_is_update_only(self):
        w=self.window
        session=Session(w.jobs,"synthetic",None)
        session._begin()
        first=session._record([event("alert",1000)])
        later=session._record([event("low",31000)])
        self.assertEqual(first[0][0],later[0][0])
        self.assertEqual((session.alarms,session.low_warnings),(1,0))
        w.refresh()
        self.wait(lambda:bool(w.rows))
        self.assertFalse(low_only(w.rows[0]))
        self.assertEqual(w.rows[0]["first_ms"],1000)

    def test_visible_names(self):
        text=environment_report()
        self.assertNotIn("runtime_v",text)
        self.assertNotIn("Правила V",text)
        self.assertIn("Профиль анализа",text)


if __name__=="__main__":
    unittest.main()
