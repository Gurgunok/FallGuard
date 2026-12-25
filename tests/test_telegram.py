"""Только подменённый транспорт. Тесты не используют реальные секреты, внешний чат или сеть."""
import io
import json
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from journal import Journal, setting, save
from notify import bind, permissions, disconnect, send_one, handle_update, Dispatcher
from telegram_api import BotError, Lease, MockAPI, Pairing, TelegramAPI

BOT = 90001
OWNER = 72001
G = "a" * 16


def event(name="alert", t=120, incident=1):
    return SimpleNamespace(event=name, ms=t, incident=incident)


def command(i, text, cid=OWNER, kind="private"):
    return {"update_id": i, "message": {"chat": {"id": cid, "type": kind},
            "from": {"id": cid, "is_bot": False}, "text": text}}


def callback(i, key, *, cid=OWNER, uid=OWNER, sender=BOT, mid=1, action="ack", generation=G, tag=None):
    return {"update_id": i, "callback_query": {"id": tag or str(i),
            "from": {"id": uid, "is_bot": False},
            "message": {"chat": {"id": cid, "type": "private"}, "message_id": mid,
                        "from": {"id": sender, "is_bot": True}},
            "data": f"fg:{generation}:{key}:{action}"}}


class TestPair(unittest.TestCase):
    def test_expired_code(self):
        """Подтверждение после 300 секунд запрещено даже при верной команде."""
        clock = [0]
        api = MockAPI()
        p = Pairing(api, clock=lambda: clock[0])
        self.addCleanup(p.close)
        self.assertEqual(len(p.code), 12)
        api.updates = [command(1, "/link " + p.code)]
        self.assertIsNotNone(p.poll())
        clock[0] = 300
        with self.assertRaisesRegex(BotError, "истёк"):
            p.confirm(approved=True)

    def test_wrong_chat_start_or_code(self):
        """Не привязывать /start, неверный код, группу или неподходящий личный чат."""
        api = MockAPI()
        p = Pairing(api, restrict_chat=OWNER)
        self.addCleanup(p.close)
        good = "/link " + p.code
        api.updates = [command(1, "/start"), command(2, "/link X"),
                       command(3, good, kind="group"), command(4, good, OWNER + 1)]
        self.assertIsNone(p.poll())
        api.updates.extend([command(5, good), command(6, good, OWNER + 5)])
        self.assertEqual(p.poll(), "••••001")
        self.assertEqual(p.code, "")
        with self.assertRaises(BotError):
            p.confirm()
        self.assertEqual(p.confirm(approved=True), (OWNER, OWNER))
        with self.assertRaises(BotError):
            p.confirm(approved=True)

    def test_webhook_and_lease(self):
        """Настроенный webhook не удаляется. Второй локальный обработчик исключён."""
        api = MockAPI()
        api.webhook = True
        with self.assertRaisesRegex(BotError, "webhook"):
            Pairing(api)
        self.assertEqual([x[0] for x in api.calls], ["getMe", "getWebhookInfo"])
        api.webhook = False
        p = Pairing(api)
        self.addCleanup(p.close)
        with self.assertRaisesRegex(BotError, "Другой процесс"):
            Pairing(api)
        p.close()
        Lease(BOT).close()

    def test_sanitized_transport(self):
        """Подменённый HTTP 409 и исключение с URL не раскрывают секрет."""
        dummy = str(BOT) + ":" + secrets.token_hex(18)
        def fail(req, timeout):
            self.assertEqual(req.get_method(), "POST")
            raise HTTPError(req.full_url, 409, dummy, {}, io.BytesIO(b"{}"))
        api = TelegramAPI(dummy, opener=fail)
        with self.assertRaises(BotError) as result:
            api.call("getUpdates")
        self.assertEqual(result.exception.kind, "conflict")
        self.assertNotIn(dummy, repr(result.exception))
        api = TelegramAPI(dummy, opener=Mock(side_effect=RuntimeError(dummy)))
        with self.assertRaises(BotError) as result:
            api.call("sendMessage", text="Тест", chat_id=OWNER)
        self.assertNotIn(dummy, repr(result.exception))
        self.assertEqual(result.exception.kind, "unknown")

    def test_fake_http_success_rate_limit(self):
        """Настоящий клиент с подменённой функцией HTTP. Разбор JSON и Retry-After."""
        def response(value):
            return io.BytesIO(json.dumps(value).encode())
        open_fake = Mock(side_effect=[response({"ok": True, "result": {"is_bot": True}}),
                                    response({"ok":False,"error_code":429,"parameters":{"retry_after":17}})])
        api = TelegramAPI(str(BOT) + ":" + secrets.token_hex(18), opener=open_fake)
        self.assertEqual(api.call("getMe"), {"is_bot": True})
        with self.assertRaises(BotError) as result:
            api.call("sendMessage", text="Тест", chat_id=OWNER)
        self.assertEqual(result.exception.retry_after, 17)
        with self.assertRaises(BotError):
            api.call("sendPhoto")


class TestTransport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite3"
        self.j = Journal(self.path)
        self.addCleanup(self.j.close)
        self.c = self.j.db
        self.api = MockAPI()
        with self.c:
            save(self.c, generation=G, chat=OWNER, user=OWNER, bot=BOT, live=0, offset=0)
        self.j.service = Mock(ready=True)
        self.run = self.j.start("Не передавать имя", camera_index=4)

    def test_no_consent(self):
        """Даже при заданном боте без включения тревог отправки нет."""
        k = self.j.record(self.run, event())
        self.assertFalse(send_one(self.c, G, self.api))
        self.assertEqual(self.j.notifications(k)[0]["status"], "Имитация")
        self.assertFalse(self.api.calls)

    def test_simulation_never_fetches_credentials(self):
        """Проверочный режим не читает переменные или хранилище, даже если база привязана."""
        with self.c:
            save(self.c, live=1)
        with patch("notify.environment", side_effect=AssertionError), patch("notify.WindowsVault.load", side_effect=AssertionError):
            with Journal(self.path, simulation=True) as j:
                self.assertIsNone(j.service)
                k = j.test_alert(local=True)
                self.assertEqual(j.notifications(k)[0]["channel"], "mock")
                with self.assertRaises(ValueError):
                    j.test_alert()

    def test_consent_camera_followups_no_dup(self):
        """Одна первичная запись и два события в том же инциденте. API не подтверждает за человека."""
        permissions(self.j, True, False)
        key = self.j.record(self.run, event())
        self.j.service.wake.assert_called_once()
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertEqual(self.j.entries()[0]["delivery"], "Принято API")
        self.assertIsNone(self.j.entries()[0]["mark"])
        for name, t in [("alert", 140), ("inactive", 1420), ("inactive", 1500), ("recovered", 2300)]:
            self.assertEqual(self.j.record(self.run, event(name, t)), key)
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertFalse(send_one(self.c, G, self.api))
        self.assertEqual(self.api.sent, 3)
        for method, data in self.api.calls:
            self.assertEqual(method, "sendMessage")
            self.assertEqual(data["chat_id"], OWNER)
            self.assertIn(f"Инцидент № {key}", data["text"])
            self.assertIn("Камера № 4", data["text"])
            self.assertNotIn("Не передавать", data["text"])
            self.assertEqual(len(data["reply_markup"]["inline_keyboard"]), 3)

    def test_test_button_single_attempt(self):
        """Одно нажатие даёт одну помеченную попытку даже при HTTP 429."""
        k = self.j.test_alert()
        self.api.errors.append(BotError("limit", 1))
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertFalse(send_one(self.c, G, self.api, lambda: time.time() + 5))
        self.assertEqual(len(self.api.calls), 1)
        self.assertIn("ТЕСТ", self.api.calls[0][1]["text"])
        self.assertEqual(self.j.notifications(k)[0]["attempts"], 1)

    def test_demo_single_incident(self):
        """Файл требует отдельного разового разрешения. Уточнения сохраняют тестовую пометку."""
        run = self.j.start("пример.mp4")
        permissions(self.j, True, True)
        k = self.j.record(run, event())
        self.j.record(run, event("inactive", 1450))
        second = self.j.record(run, event(incident=2))
        self.assertEqual(self.j.notifications(second)[0]["channel"], "mock")
        self.assertEqual([r["channel"] for r in self.j.notifications(k)], ["telegram", "telegram"])
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertIn("ТЕСТ", self.api.calls[0][1]["text"])
        self.assertNotIn("пример.mp4", self.api.calls[0][1]["text"])

    def test_callback_auth_and_persist(self):
        """Чужие пользователи, чат, бот, номер сообщения и старая сессия отвергаются."""
        key = self.j.test_alert()
        send_one(self.c, G, self.api)
        for i, bad in enumerate([{"cid": 42}, {"sender": 1}, {"mid": 112}, {"uid": 1},
                                  {"generation":"b"*16}, {"action":"unknown"}],1):
            self.assertFalse(handle_update(self.c, G, callback(i, key, **bad)))
        self.assertIsNone(self.j.entries()[0]["mark"])
        ack = callback(7, key, tag="abc")
        self.assertTrue(handle_update(self.c, G, ack))
        self.assertFalse(handle_update(self.c, G, ack))
        self.assertFalse(handle_update(self.c, G, callback(8, key, tag="abc", action="false")))
        self.assertTrue(handle_update(self.c, G, callback(9, key, action="resolved")))
        self.assertFalse(handle_update(self.c, G, callback(10, key)))
        with Journal(self.path, simulation=True) as db:
            self.assertEqual(db.entries()[0]["mark"], "resolved")
            self.assertEqual([r["code"] for r in db.history(key)], ["alert", "ack", "resolved"])
            self.assertEqual(setting(db.db, "offset"), "11")
            self.assertEqual(db.notifications(key)[0]["status"], "Принято API")

    def test_callback_false(self):
        """Отметка ложной тревоги разрешена владельцу."""
        key = self.j.test_alert()
        send_one(self.c, G, self.api)
        self.assertTrue(handle_update(self.c, G, callback(11, key, action="false")))
        self.assertEqual(self.j.entries()[0]["mark"], "false")

    def test_cancel_before_send(self):
        """Выключение камеры отменяет очередь. Не отправляет старые тревоги при включении."""
        permissions(self.j, True, False)
        key = self.j.record(self.run, event())
        permissions(self.j, False, False)
        self.assertFalse(send_one(self.c, G, self.api))
        self.assertEqual(self.j.notifications(key)[0]["status"], "Отменено")

    def test_limit_and_expiry(self):
        """Запросы строго до трёх раз. По окончании срока API не вызывается."""
        permissions(self.j, True, False)
        key = self.j.record(self.run, event())
        t = [time.time()]
        self.api.errors = [BotError("limit", 2) for _ in range(4)]
        for retry in range(3):
            self.assertTrue(send_one(self.c, G, self.api, lambda:t[0]))
            t[0] += 10
        self.assertFalse(send_one(self.c, G, self.api, lambda:t[0]))
        self.assertEqual(self.j.notifications(key)[0]["attempts"], 3)
        self.assertEqual(self.j.notifications(key)[0]["status"], "Ошибка")
        other = self.j.record(self.run, event(incident=2))
        self.assertFalse(send_one(self.c, G, self.api, lambda:t[0]+100))
        self.assertEqual(self.j.notifications(other)[0]["status"], "Истекло")
        self.assertEqual(len(self.api.calls), 3)

    def test_retry_success_and_ambiguous(self):
        """После сетевого отказа до передачи возможен повтор, при потере ответа дубля нет."""
        permissions(self.j, True, False)
        key = self.j.record(self.run, event())
        self.api.errors = [BotError("network", 2)]
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertFalse(send_one(self.c, G, self.api))
        self.assertTrue(send_one(self.c, G, self.api, lambda:time.time()+6))
        self.assertEqual(self.j.notifications(key)[0]["status"], "Принято API")
        self.api.errors = [BotError("unknown")]
        other = self.j.record(self.run, event(incident=2))
        self.assertTrue(send_one(self.c, G, self.api))
        self.assertFalse(send_one(self.c, G, self.api, lambda:time.time()+6))
        self.assertEqual(self.j.notifications(other)[0]["status"], "Нет ответа API")

    def test_pair_disconnect_repair(self):
        """Закрытие привязки очищает секрет в макете, отменяет очередь и разрешает новую привязку."""
        vault = Mock()
        disconnect(self.j, vault)
        for _ in range(2):
            api = MockAPI()
            p = Pairing(api)
            self.addCleanup(p.close)
            api.updates.append(command(1, "/link " + p.code))
            p.poll()
            with patch.object(self.j, "resume"):
                bind(self.j, p, secrets.token_hex(10), approved=True, vault=vault)
            self.assertEqual(setting(self.c, "live"), "0")
            self.assertEqual(setting(self.c, "user"), str(OWNER))
            self.j.service = Mock(ready=True)
            k = self.j.test_alert()
            disconnect(self.j, vault)
            self.assertFalse(setting(self.c, "chat"))
            self.assertEqual(self.j.notifications(k)[0]["status"], "Отменено")
        self.assertEqual(vault.return_value.store.call_count, 2)
        self.assertEqual(vault.return_value.remove.call_count, 2)

    def test_background_mock_roundtrip(self):
        """Реальный диспетчер проходит полный цикл с макетом API. Внешних вызовов нет."""
        def wait(predicate):
            for _ in range(150):
                if predicate():
                    return True
                time.sleep(0.02)
            return False
        service = self.j.service = Dispatcher(self.path, client=self.api)
        service.start()
        try:
            self.assertTrue(wait(lambda:service.ready))
            key = self.j.test_alert()
            self.assertTrue(wait(lambda:self.j.notifications(key)[0]["status"] == "Принято API"))
            self.api.updates.append(callback(9, key))
            self.assertTrue(wait(lambda:self.j.entries()[0]["mark"]=="ack"))
            self.assertTrue(wait(lambda:any(m=="answerCallbackQuery" for m,_ in self.api.calls)))
            self.assertEqual(self.api.sent, 1)
        finally:
            service.stop()
            service.worker.join(timeout=3)
            self.assertFalse(service.worker.is_alive())


if __name__ == "__main__":
    unittest.main()
