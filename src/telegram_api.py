"""Клиент Bot API, хранение токена и привязка. При импорте внешних вызовов нет."""
import ctypes
from ctypes import wintypes as w
import json
import os
import re
import secrets
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPRedirectHandler, Request


class BotError(Exception):
    """Ошибки с фиксированными пояснениями. URL, токен и ответы сервера не сохраняются."""
    MESSAGES = {
        "token": "Проверьте токен выделенного бота.",
        "conflict": "Другой процесс получает обновления. Остановите его и повторите подключение.",
        "webhook": "Для бота уже настроен webhook. Используйте отдельного бота.",
        "denied": "Чат недоступен. Проверьте запуск бота и блокировки.",
        "expired": "Код истёк. Запросите новый код.",
        "confirm": "Подтвердите выбранного получателя на этом компьютере.",
        "network": "Нет соединения с Telegram. Проверьте сеть.",
        "unknown": "Ответ не получен. Во избежание дубля автоматического повтора нет.",
        "limit": "Telegram ограничил частоту запросов.",
        "format": "Telegram не принял запрос.",
        "storage": "Нет доступа к защищённому хранилищу Windows. Можно использовать переменные среды.",
        "environment": "Переменные среды отсутствуют или не соответствуют привязке.",
        "cancel": "Операция отменена.",
    }

    def __init__(self, kind, retry_after=0):
        self.kind = kind
        self.retry_after = retry_after
        super().__init__(self.MESSAGES[kind])


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class TelegramAPI:
    """Только фиксированный узел Telegram. Перенаправления на другие URL запрещены."""
    def __init__(self, token, opener=None):
        if not re.fullmatch(r"[1-9][0-9]{3,15}:[A-Za-z0-9_-]{20,128}", token):
            raise BotError("token")
        self._token = token
        self._open = opener or build_opener(_NoRedirect()).open

    @staticmethod
    def _body(method, params):
        if method not in ("sendPhoto", "sendVideo"):
            return json.dumps(params, ensure_ascii=False).encode("utf-8"), "application/json"
        # Принимаются только фактические байты, нельзя передать локальный путь, URL или чужой file_id.
        key, filename, mime, limit = (("photo", "frame.jpg", "image/jpeg", 9_000_000)
                                      if method == "sendPhoto" else
                                      ("video", "clip.mp4", "video/mp4", 48_000_000))
        data = params.get(key)
        if (set(params) != {key, "chat_id", "caption"} or type(params["chat_id"]) is not int
                or params["chat_id"] <= 0 or not isinstance(data, bytes) or not 0 < len(data) <= limit):
            raise BotError("format")
        if key == "photo" and not data.startswith(b"\xff\xd8"):
            raise BotError("format")
        if key == "video" and data[4:8] != b"ftyp":
            raise BotError("format")
        boundary = "FallGuard." + secrets.token_hex(18)
        parts = []
        for field in ("chat_id", "caption", "protect_content"):
            value = "true" if field == "protect_content" else str(params[field])
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n'
                         f'{value}\r\n'.encode("utf-8"))
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; '
                      f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n').encode())
        parts.extend((data, f"\r\n--{boundary}--\r\n".encode()))
        return b"".join(parts), "multipart/form-data; boundary=" + boundary

    def call(self, method, **params):
        if method not in ("getMe", "getWebhookInfo", "getUpdates", "sendMessage",
                          "answerCallbackQuery", "sendPhoto", "sendVideo", "editMessageReplyMarkup"):
            raise BotError("format")
        send = method in ("sendMessage", "sendPhoto", "sendVideo")
        if method == "sendMessage" and set(params) - {"chat_id", "text", "reply_markup"}:
            raise BotError("format")
        status = 200
        try:
            data, mime = self._body(method, params)
            req = Request("https://api.telegram.org/bot" + self._token + "/" + method,
                          data=data, headers={"Content-Type": mime}, method="POST")
            try:
                timeout = {"getUpdates": 9, "sendVideo": 45, "sendPhoto": 15}.get(method, 6)
                with self._open(req, timeout=timeout) as r:
                    payload = r.read(4_000_000)
            except HTTPError as ex:
                status = ex.code
                with ex:
                    payload = ex.read(32_768)
            try:
                response = json.loads(payload)
            except (ValueError, UnicodeError):
                response = {}
            if status == 200 and response.get("ok") is True and "result" in response:
                return response["result"]
            status = int(response.get("error_code", status))
            if status == 429:
                wait = int(response.get("parameters", {}).get("retry_after", 4))
                raise BotError("limit", max(1, wait))
            if status in (401, 404):
                raise BotError("token")
            if status == 409:
                raise BotError("conflict")
            if status == 403:
                raise BotError("denied")
            if 400 <= status < 500:
                raise BotError("format")
            raise BotError("unknown" if send else "network")
        except BotError:
            raise
        except URLError as ex:
            # При отказе подключения запрос ещё не поступил на сервер.
            if isinstance(ex.reason, ConnectionRefusedError):
                raise BotError("network", 2) from None
        except Exception:
            pass
        raise BotError("unknown" if send else "network") from None


class MockAPI:
    """Имитация обмена без сокетов, настоящих секретов и обращения к учётным данным."""
    def __init__(self, updates=(), bot=90001):
        self.bot = bot
        self.calls = []
        self.updates = list(updates)
        self.errors = []
        self.webhook = False
        self.sent = 0

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "getMe":
            return {"id": self.bot, "username": "demo_local_bot", "is_bot": True}
        if method == "getWebhookInfo":
            return {"url": "занят" if self.webhook else ""}
        if method == "getUpdates":
            items = [x for x in self.updates if x["update_id"] >= params["offset"]]
            if not items:
                time.sleep(0.01)
            return items
        if method in ("sendMessage", "sendPhoto", "sendVideo"):
            if self.errors:
                raise self.errors.pop(0)
            self.sent += 1
            return {"message_id": self.sent}
        if method in ("answerCallbackQuery", "editMessageReplyMarkup"):
            return True
        raise BotError("format")


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
        ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
        ("CredentialBlobSize", w.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
        ("Attributes", ctypes.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)
    ]


def _win_function(lib, name, result, *args):
    if os.name != "nt":
        raise BotError("storage")
    fn = getattr(ctypes.WinDLL(lib, use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


class WindowsVault:
    """Отдельный CRED_TYPE_GENERIC для каждой привязки текущего пользователя Windows."""
    def __init__(self, generation):
        self.target = "FallGuard/Telegram/" + generation

    def store(self, token):
        data = token.encode("utf-8")
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        cred = _Credential(Type=1, TargetName=self.target, UserName="FallGuard",
                           Persist=2, CredentialBlobSize=len(data), CredentialBlob=buf)
        try:
            write = _win_function("Advapi32", "CredWriteW", w.BOOL, ctypes.POINTER(_Credential), w.DWORD)
            if not write(ctypes.byref(cred), 0):
                raise BotError("storage")
        finally:
            ctypes.memset(buf, 0, len(data))

    def load(self):
        cred = ctypes.POINTER(_Credential)()
        read = _win_function("Advapi32", "CredReadW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD,
                             ctypes.POINTER(ctypes.POINTER(_Credential)))
        free = _win_function("Advapi32", "CredFree", None, ctypes.c_void_p)
        if not read(self.target, 1, 0, ctypes.byref(cred)):
            raise BotError("storage")
        try:
            return ctypes.string_at(cred.contents.CredentialBlob,
                                     cred.contents.CredentialBlobSize).decode("utf-8")
        finally:
            free(cred)

    def remove(self):
        delete = _win_function("Advapi32", "CredDeleteW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD)
        if not delete(self.target, 1, 0) and ctypes.get_last_error() != 1168:
            raise BotError("storage")


def environment():
    """Вызывается только при явно выбранном способе привязки."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or (chat and not re.fullmatch(r"[1-9][0-9]{0,18}", chat)):
        raise BotError("environment")
    return token, int(chat) if chat else None


class Lease:
    """Единственный потребитель обновлений на бота. В Windows действует между процессами."""
    _guard = threading.Lock()
    _busy = set()

    def __init__(self, bot):
        self.bot = bot
        self.handle = None
        self.held = False
        with self._guard:
            if bot in self._busy:
                raise BotError("conflict")
            if os.name == "nt":
                create = _win_function("kernel32", "CreateMutexW", w.HANDLE,
                                       ctypes.c_void_p, w.BOOL, w.LPCWSTR)
                ctypes.set_last_error(0)
                self.handle = create(None, False, "Local\\FallGuardPolling_" + str(bot))
                if not self.handle or ctypes.get_last_error() == 183:
                    if self.handle:
                        _win_function("kernel32", "CloseHandle", w.BOOL, w.HANDLE)(self.handle)
                    raise BotError("conflict")
            self._busy.add(bot)
            self.held = True

    def close(self):
        with self._guard:
            if self.held:
                if self.handle:
                    _win_function("kernel32", "CloseHandle", w.BOOL, w.HANDLE)(self.handle)
                self._busy.discard(self.bot)
                self.held = False


def identity(api):
    me = api.call("getMe")
    if not me.get("is_bot") or not me.get("username") or not isinstance(me.get("id"), int):
        raise BotError("token")
    if api.call("getWebhookInfo").get("url"):
        raise BotError("webhook")
    return me


def updates(api, offset):
    return api.call("getUpdates", offset=offset, timeout=3, limit=50,
                    allowed_updates=["message", "callback_query"])


def masked(n):
    return "••••" + str(int(n))[-3:]


class Pairing:
    """Одноразовый запрос на 300 секунд. Имя пользователя и содержимое переписки не сохраняются."""
    def __init__(self, api, restrict_chat=None, clock=time.monotonic):
        self.api = api
        self.clock = clock
        self.restrict_chat = restrict_chat
        self.candidate = None
        self.consumed = False
        self.offset = 0
        self.me = identity(api)
        self.lease = Lease(self.me["id"])
        self.code = secrets.token_hex(6).upper()
        self.until = clock() + 300

    def _check(self):
        if self.consumed:
            raise BotError("cancel")
        if self.clock() >= self.until:
            self.close()
            raise BotError("expired")

    def poll(self):
        self._check()
        if self.candidate:
            return masked(self.candidate[0])
        for item in updates(self.api, self.offset):
            self._check()
            if item["update_id"] < self.offset:
                continue
            self.offset = item["update_id"] + 1
            msg = item.get("message", {})
            chat = msg.get("chat", {})
            user = msg.get("from", {})
            cid, uid = chat.get("id"), user.get("id")
            if (chat.get("type") == "private" and type(cid) is int and cid > 0 and
                    cid == uid and user.get("is_bot") is False and
                    (self.restrict_chat is None or self.restrict_chat == cid) and
                    msg.get("text", "").strip() == "/link " + self.code):
                self.candidate = (cid, uid)
                self.code = ""
                return masked(cid)
        self._check()
        return None

    def confirm(self, *, approved=False):
        self._check()
        if not approved or not self.candidate:
            raise BotError("confirm")
        self.close()
        return self.candidate

    def close(self):
        self.consumed = True
        self.code = ""
        self.lease.close()
