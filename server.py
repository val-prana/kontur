"""Локальная учебная основа. Только Python 3.10+, без внешних сервисов."""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextlib import contextmanager
from email.message import EmailMessage
from email.utils import formatdate
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

STATUSES = {"new": "Новая", "in_progress": "В работе", "done": "Готово"}
NEXT = {"new": "in_progress", "in_progress": "done"}
SESSION_SECONDS = 8 * 60 * 60
ITERATIONS = 600_000
USERS = [("client-a", "Клиент А", "client"), ("client-b", "Клиент Б", "client"), ("operator", "Оператор", "operator")]

CODE_TTL = 10 * 60
CODE_ATTEMPTS = 5
LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,20}$")
REGISTER_MAIL = (
    "Здравствуйте!\n\n"
    "Вы регистрируетесь в учебном портале студии «Контур».\n"
    "Логин: {login}\n"
    "Код подтверждения: {code}\n\n"
    "Код действует {minutes} минут. Никому его не передавайте.\n"
    "Пароль, который вы указали, мы в письме не отправляем: так безопаснее.\n\n"
    "Если вы не регистрировались, просто не вводите код.\n"
)
LOGIN_MAIL = (
    "Здравствуйте!\n\n"
    "Кто-то запросил вход в учебный портал студии «Контур» по этому адресу.\n"
    "Вход: {login}\n"
    "Код для входа: {code}\n\n"
    "Код действует {minutes} минут и подходит только для одного входа.\n"
    "Если это были не вы, ничего не вводите: без кода войти нельзя.\n"
)


def saved_setting(name):
    """Настройка из окружения, а если процесс её не унаследовал — из профиля Windows.

    Так сервер видит значения, сохранённые командой setx, даже если запущен
    из окна, открытого раньше. Значения никогда не печатаются и не логируются.
    """
    value = os.environ.get(name, "")
    if value:
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except Exception:
        return ""


def smtp_settings():
    """Настройки почты из окружения. Значения нигде не печатаются."""
    try:
        port = int(saved_setting("PORTAL_SMTP_PORT") or "587")
    except ValueError:
        port = 587
    return {
        "host": saved_setting("PORTAL_SMTP_HOST").strip(),
        "port": port,
        "user": saved_setting("PORTAL_SMTP_USER").strip(),
        "password": saved_setting("PORTAL_SMTP_PASSWORD"),
        "sender": (saved_setting("PORTAL_SMTP_FROM") or saved_setting("PORTAL_SMTP_USER")).strip(),
        "tls": (saved_setting("PORTAL_SMTP_TLS") or "starttls").strip().lower(),
    }


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS).hex()


def code_hash(code, salt):
    return hashlib.sha256(salt + str(code).encode("utf-8")).hexdigest()


def mask_email(email):
    local, _, domain = str(email).partition("@")
    return (local[:1] or "*") + "***@" + domain


@contextmanager
def connect(db):
    con = sqlite3.connect(db, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()


def migrate(con):
    """Добавляет таблицы и столбцы, не теряя существующие заявки и сеансы."""
    columns = {row["name"] for row in con.execute("PRAGMA table_info(users)")}
    if "email" not in columns:
        con.execute("ALTER TABLE users ADD COLUMN email TEXT")
    if "email_verified" not in columns:
        con.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")
    if "created_at" not in columns:
        con.execute("ALTER TABLE users ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS codes(
      id INTEGER PRIMARY KEY,
      login TEXT NOT NULL,
      email TEXT NOT NULL,
      purpose TEXT NOT NULL CHECK(purpose IN ('register','login')),
      code_hash TEXT NOT NULL,
      code_salt BLOB NOT NULL,
      payload TEXT,
      expires INTEGER NOT NULL,
      attempts INTEGER NOT NULL DEFAULT 0,
      used INTEGER NOT NULL DEFAULT 0,
      created INTEGER NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS user_email ON users(email) WHERE email IS NOT NULL;
    CREATE INDEX IF NOT EXISTS code_lookup ON codes(login,purpose,used);
    """)


def write_spool(directory, to, subject, text):
    """Локальный ящик: письмо кладётся файлом, внешний сервис не нужен."""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    path = folder / f"{stamp}-{secrets.token_hex(3)}.eml"
    sender = smtp_settings()["sender"] or "portal@localhost"
    path.write_text(
        f"From: {sender}\nTo: {to}\nSubject: {subject}\nDate: {formatdate(localtime=True)}\n"
        f"Content-Type: text/plain; charset=utf-8\n\n{text}\n",
        encoding="utf-8",
    )
    return path


def deliver_mail(directory, to, subject, text):
    """Пытается отправить письмо по SMTP; если почта не настроена, кладёт в локальный ящик."""
    settings = smtp_settings()
    if not settings["host"]:
        write_spool(directory, to, subject, text)
        return "spool"
    message = EmailMessage()
    message["From"] = settings["sender"] or settings["user"] or "portal@localhost"
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    try:
        if settings["tls"] == "ssl":
            client = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=10,
                                      context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(settings["host"], settings["port"], timeout=10)
        with client:
            client.ehlo()
            if settings["tls"] == "starttls":
                client.starttls(context=ssl.create_default_context())
                client.ehlo()
            if settings["user"] and settings["password"]:
                client.login(settings["user"], settings["password"])
            client.send_message(message)
        return "smtp"
    except Exception:
        # Ошибку почтового сервера не показываем и секреты не логируем.
        write_spool(directory, to, subject, text)
        print("Почта: письмо не отправлено, сохранено в локальный ящик.")
        return "spool-failed"


def initialize(db, password):
    if len(password) < 10:
        raise ValueError("Нужен учебный пароль длиной от 10 символов.")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    with connect(db) as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL,
          label TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('client','operator')),
          salt BLOB NOT NULL, password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,
          user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
          title TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new'
          CHECK(status IN ('new','in_progress','done')), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id),
          author_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL REFERENCES requests(id),
          actor_id INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts(bucket TEXT PRIMARY KEY, started INTEGER NOT NULL, count INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS request_owner ON requests(user_id);
        CREATE INDEX IF NOT EXISTS message_request ON messages(request_id);
        """)
        migrate(con)
        if con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            raise ValueError("База уже подготовлена. Существующие входы и заявки не изменены.")
        for login, label, role in USERS:
            salt = secrets.token_bytes(16)
            con.execute("INSERT INTO users(login,label,role,salt,password_hash) VALUES(?,?,?,?,?)",
                        (login, label, role, salt, password_hash(password, salt)))
        now = int(time.time())
        for owner, title, body in [(1, "Лендинг для студии «Контур»", "Нужна страница с описанием услуг и формой заявки."),
                                  (2, "Каталог мастерской «Линия»", "Нужен каталог из шести вымышленных товаров без оплаты.")]:
            rid = con.execute("INSERT INTO requests(user_id,title,body,created_at,updated_at) VALUES(?,?,?,?,?)",
                              (owner, title, body, now, now)).lastrowid
            con.execute("INSERT INTO history(request_id,actor_id,status,created_at) VALUES(?,?,?,?)", (rid, owner, "new", now))


class ApiError(Exception):
    def __init__(self, status, message, field=None):
        self.status, self.message, self.field = status, message, field


def clean(data, key, low, high):
    value = data.get(key)
    if not isinstance(value, str):
        raise ApiError(400, "Заполните текстовое поле.", key)
    value = value.strip()
    if not low <= len(value) <= high:
        raise ApiError(400, f"Нужно от {low} до {high} символов.", key)
    return value


def fields(data, allowed):
    if set(data) - set(allowed):
        raise ApiError(400, "Запрос содержит неизвестные поля.")


class PortalServer(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, db, web):
        self.db, self.web = Path(db), Path(web)
        self.mail_dir = self.db.parent / "mail"
        super().__init__(address, Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.authority = f"127.0.0.1:{self.server_port}"
        # Constant fake verification prevents a cheap username-existence shortcut.
        self.fake_salt = secrets.token_bytes(16)
        self.fake_hash = password_hash(secrets.token_urlsafe(24), self.fake_salt)


class Handler(BaseHTTPRequestHandler):
    server_version = "TrainingPortal"
    sys_version = ""

    def log_message(self, *_):
        pass  # Не записываем логины, пароли, сообщения и cookie в журналы.

    def reply(self, status, payload, cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.common("application/json; charset=utf-8", len(body))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def common(self, content_type, length):
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

    def check_host(self):
        if self.headers.get("Host") != self.server.authority:
            raise ApiError(403, "Откройте портал по адресу 127.0.0.1, указанному при запуске.")

    def json_body(self):
        if self.headers.get("Origin") != self.server.origin:
            raise ApiError(403, "Запрос разрешён только со страницы этого портала.")
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            raise ApiError(415, "Нужен запрос в формате JSON.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Не удалось прочитать длину запроса.")
        if not 0 < size <= 16384:
            # Consume a bounded rejected body so Windows can deliver the 413
            # response instead of resetting a socket with unread request bytes.
            if 16384 < size <= 65536:
                self.rfile.read(size)
            raise ApiError(413, "Запрос пустой или слишком большой.")
        try:
            data = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError):
            raise ApiError(400, "Не удалось прочитать JSON.")
        if not isinstance(data, dict):
            raise ApiError(400, "Нужен JSON-объект.")
        return data

    def token_hash(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            token = cookie["portal_session"].value
        except (KeyError, ValueError, CookieError):
            return ""
        return hashlib.sha256(token.encode()).hexdigest()

    def user(self, con):
        row = con.execute("SELECT u.id,u.label,u.role FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>?",
                          (self.token_hash(), int(time.time()))).fetchone()
        if not row:
            raise ApiError(401, "Войдите в портал.")
        return dict(row)

    def accessible_request(self, con, rid, user):
        row = con.execute("SELECT r.*,u.label AS owner_label FROM requests r JOIN users u ON u.id=r.user_id WHERE r.id=?", (rid,)).fetchone()
        if not row or (user["role"] != "operator" and row["user_id"] != user["id"]):
            raise ApiError(404, "Заявка недоступна или не существует.")
        return dict(row)

    def new_session(self, con, row):
        now = int(time.time())
        con.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        con.execute("DELETE FROM sessions WHERE token_hash=?", (self.token_hash(),))
        token = secrets.token_urlsafe(32)
        con.execute("INSERT INTO sessions VALUES(?,?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), row["id"], now + SESSION_SECONDS))
        return f"portal_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"

    def limit(self, name, maximum):
        now, bucket = int(time.time()), f"{name}:{self.client_address[0]}"
        with connect(self.server.db) as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT * FROM attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row["started"] > now - 60 and row["count"] >= maximum:
                raise ApiError(429, "Слишком много попыток. Подождите минуту и повторите.")
            if not row or row["started"] <= now - 60:
                con.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,1)", (bucket, now))
            else:
                con.execute("UPDATE attempts SET count=count+1 WHERE bucket=?", (bucket,))

    def issue_code(self, con, login, email, purpose, payload):
        now = int(time.time())
        code = "%06d" % secrets.randbelow(1000000)
        salt = secrets.token_bytes(16)
        con.execute("DELETE FROM codes WHERE login=? AND purpose=? AND used=0", (login, purpose))
        con.execute(
            "INSERT INTO codes(login,email,purpose,code_hash,code_salt,payload,expires,attempts,used,created)"
            " VALUES(?,?,?,?,?,?,?,0,0,?)",
            (login, email, purpose, code_hash(code, salt), salt, payload, now + CODE_TTL, now))
        return code

    def take_code(self, con, login, purpose, code):
        now = int(time.time())
        row = con.execute("SELECT * FROM codes WHERE login=? AND purpose=? AND used=0 ORDER BY id DESC LIMIT 1",
                          (login, purpose)).fetchone()
        if not row:
            raise ApiError(400, "Код не найден. Запросите новый.")
        if row["expires"] < now:
            raise ApiError(400, "Срок действия кода истёк. Запросите новый.")
        if row["attempts"] >= CODE_ATTEMPTS:
            raise ApiError(429, "Слишком много попыток. Запросите новый код.")
        if not hmac.compare_digest(code_hash(code, row["code_salt"]), row["code_hash"]):
            # Счётчик попыток фиксируем до отказа, иначе транзакция откатит его.
            con.execute("UPDATE codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
            con.commit()
            raise ApiError(400, "Неверный код. Проверьте письмо.")
        con.execute("UPDATE codes SET used=1 WHERE id=?", (row["id"],))
        return row

    def code_value(self, data):
        code = data.get("code")
        if not isinstance(code, str):
            raise ApiError(400, "Введите код из письма.", "code")
        code = code.strip()
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ApiError(400, "Код — это шесть цифр из письма.", "code")
        return code

    def login(self, data):
        fields(data, ["login", "password"])
        login = clean(data, "login", 1, 80)
        password = data.get("password")
        if not isinstance(password, str) or not 1 <= len(password) <= 200:
            raise ApiError(400, "Введите пароль длиной до 200 символов.", "password")
        now = int(time.time())
        # Per-address limit is deliberately small for this local training service.
        with connect(self.server.db) as con:
            con.execute("BEGIN IMMEDIATE")
            bucket = self.client_address[0]
            row = con.execute("SELECT * FROM attempts WHERE bucket=?", (bucket,)).fetchone()
            if row and row["started"] > now - 60 and row["count"] >= 12:
                raise ApiError(429, "Слишком много попыток. Подождите минуту.")
            if not row or row["started"] <= now - 60:
                con.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,1)", (bucket, now))
            else:
                con.execute("UPDATE attempts SET count=count+1 WHERE bucket=?", (bucket,))
        with connect(self.server.db) as con:
            row = con.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
            salt = row["salt"] if row else self.server.fake_salt
            expected = row["password_hash"] if row else self.server.fake_hash
            valid = hmac.compare_digest(password_hash(password, salt), expected)
            if not row or not valid:
                raise ApiError(401, "Не удалось войти. Проверьте логин и пароль.")
            user = {k: row[k] for k in ("id", "label", "role")}
            cookie = self.new_session(con, row)
        self.reply(200, {"user": user}, cookie)

    def register(self, data):
        fields(data, ["login", "email", "password", "password_repeat"])
        login = clean(data, "login", 3, 32).lower()
        if not LOGIN_RE.fullmatch(login):
            raise ApiError(400, "Логин: 3–32 символа, латиница, цифры, точка, дефис, подчёркивание.", "login")
        email = clean(data, "email", 3, 254).lower()
        if not EMAIL_RE.fullmatch(email):
            raise ApiError(400, "Укажите адрес почты вида name@example.ru.", "email")
        password = data.get("password")
        if not isinstance(password, str) or not 10 <= len(password) <= 200:
            raise ApiError(400, "Пароль: от 10 до 200 символов.", "password")
        repeat = data.get("password_repeat")
        if repeat is not None and repeat != password:
            raise ApiError(400, "Пароли не совпадают.", "password_repeat")
        self.limit("register", 8)
        salt = secrets.token_bytes(16)
        payload = json.dumps({
            "salt": salt.hex(),
            "hash": password_hash(password, salt),
            "label": "Клиент " + login,
        })
        with connect(self.server.db) as con:
            taken = con.execute("SELECT login FROM users WHERE login=? OR (email IS NOT NULL AND email=?)",
                                (login, email)).fetchone()
            if taken:
                if taken["login"] == login:
                    raise ApiError(409, "Этот логин уже занят. Выберите другой.", "login")
                raise ApiError(409, "На эту почту уже зарегистрирован вход.", "email")
            code = self.issue_code(con, login, email, "register", payload)
        delivery = deliver_mail(self.server.mail_dir, email, "Код подтверждения регистрации",
                                REGISTER_MAIL.format(login=login, code=code, minutes=CODE_TTL // 60))
        self.reply(201, {"ok": True, "delivery": delivery, "email": mask_email(email),
                         "minutes": CODE_TTL // 60})

    def verify_registration(self, data):
        fields(data, ["login", "code"])
        login = clean(data, "login", 3, 32).lower()
        code = self.code_value(data)
        self.limit("verify", 10)
        with connect(self.server.db) as con:
            row = self.take_code(con, login, "register", code)
            payload = json.loads(row["payload"])
            if con.execute("SELECT 1 FROM users WHERE login=?", (login,)).fetchone():
                raise ApiError(409, "Этот логин уже занят.", "login")
            uid = con.execute(
                "INSERT INTO users(login,label,role,salt,password_hash,email,email_verified,created_at)"
                " VALUES(?,?,?,?,?,?,1,?)",
                (login, payload["label"], "client", bytes.fromhex(payload["salt"]),
                 payload["hash"], row["email"], int(time.time()))).lastrowid
            user = {"id": uid, "label": payload["label"], "role": "client"}
            cookie = self.new_session(con, user)
        self.reply(201, {"user": user}, cookie)

    def request_login_code(self, data):
        fields(data, ["login"])
        value = clean(data, "login", 1, 254).lower()
        self.limit("code", 6)
        with connect(self.server.db) as con:
            row = con.execute("SELECT id,login,label,role,email FROM users WHERE login=? OR (email IS NOT NULL AND email=?)",
                              (value, value)).fetchone()
            if not row:
                raise ApiError(404, "Такой вход не найден. Зарегистрируйтесь или войдите по паролю.")
            if not row["email"]:
                raise ApiError(400, "Для этого входа не указана почта. Войдите по паролю.", "login")
            email, login = row["email"], row["login"]
            code = self.issue_code(con, login, email, "login", None)
        delivery = deliver_mail(self.server.mail_dir, email, "Код для входа в портал",
                                LOGIN_MAIL.format(login=login, code=code, minutes=CODE_TTL // 60))
        self.reply(200, {"ok": True, "delivery": delivery, "email": mask_email(email),
                         "minutes": CODE_TTL // 60})

    def login_with_code(self, data):
        fields(data, ["login", "code"])
        login = clean(data, "login", 1, 254).lower()
        code = self.code_value(data)
        self.limit("verify", 10)
        with connect(self.server.db) as con:
            row = self.take_code(con, login, "login", code)
            target = con.execute("SELECT id,label,role FROM users WHERE login=?", (row["login"],)).fetchone()
            if not target:
                raise ApiError(404, "Такой вход не найден.")
            user = dict(target)
            cookie = self.new_session(con, target)
        self.reply(200, {"user": user}, cookie)

    def list_users(self, con, user):
        if user["role"] != "operator":
            raise ApiError(403, "Список пользователей доступен оператору.")
        rows = con.execute(
            "SELECT u.id,u.login,u.label,u.role,u.email,u.email_verified,u.created_at,"
            "(SELECT COUNT(*) FROM requests r WHERE r.user_id=u.id) AS requests "
            "FROM users u ORDER BY u.id").fetchall()
        return {"users": [dict(r) for r in rows]}

    def change_role(self, con, user, target_id, data):
        fields(data, ["role"])
        if user["role"] != "operator":
            raise ApiError(403, "Роль меняет только оператор.")
        wanted = data.get("role")
        if wanted not in ("client", "operator"):
            raise ApiError(400, "Выберите роль: client или operator.", "role")
        con.execute("BEGIN IMMEDIATE")
        target = con.execute("SELECT id,login,role FROM users WHERE id=?", (target_id,)).fetchone()
        if not target:
            raise ApiError(404, "Пользователь не найден.")
        if target["id"] == user["id"]:
            raise ApiError(409, "Свою роль изменить нельзя.")
        if target["role"] == wanted:
            return {"ok": True, "unchanged": True}
        if target["role"] == "operator" and wanted == "client":
            operators = con.execute("SELECT COUNT(*) FROM users WHERE role='operator'").fetchone()[0]
            if operators <= 1:
                raise ApiError(409, "В портале должен остаться хотя бы один оператор.")
        con.execute("UPDATE users SET role=? WHERE id=?", (wanted, target_id))
        return {"ok": True, "role": wanted}

    def delete_user(self, con, user, target_id, data):
        fields(data, [])
        if user["role"] != "operator":
            raise ApiError(403, "Удаление доступно оператору.")
        con.execute("BEGIN IMMEDIATE")
        target = con.execute("SELECT id,login,role FROM users WHERE id=?", (target_id,)).fetchone()
        if not target:
            raise ApiError(404, "Пользователь не найден.")
        if target["id"] == user["id"]:
            raise ApiError(409, "Нельзя удалить свой вход.")
        if target["role"] == "operator":
            operators = con.execute("SELECT COUNT(*) FROM users WHERE role='operator'").fetchone()[0]
            if operators <= 1:
                raise ApiError(409, "В портале должен остаться хотя бы один оператор.")
        used = con.execute(
            "SELECT (SELECT COUNT(*) FROM requests WHERE user_id=?) + "
            "(SELECT COUNT(*) FROM messages WHERE author_id=?) + "
            "(SELECT COUNT(*) FROM history WHERE actor_id=?)",
            (target_id, target_id, target_id)).fetchone()[0]
        if used:
            raise ApiError(409, "У пользователя есть заявки или сообщения. Удалять такую запись нельзя.")
        con.execute("DELETE FROM sessions WHERE user_id=?", (target_id,))
        con.execute("DELETE FROM codes WHERE login=?", (target["login"],))
        con.execute("DELETE FROM users WHERE id=?", (target_id,))
        return {"ok": True}

    def dispatch(self, method):
        self.check_host()
        path = urlsplit(self.path).path
        if method == "GET" and path == "/api/health":
            return self.reply(200, {"ok": True, "mode": "local-training"})
        data = self.json_body() if method == "POST" else None
        if method == "POST" and path == "/api/login":
            return self.login(data)
        if method == "POST" and path == "/api/register":
            return self.register(data)
        if method == "POST" and path == "/api/register/verify":
            return self.verify_registration(data)
        if method == "POST" and path == "/api/login/code":
            return self.request_login_code(data)
        if method == "POST" and path == "/api/login/code/verify":
            return self.login_with_code(data)
        if path.startswith("/api/"):
            with connect(self.server.db) as con:
                user = self.user(con)
                if method == "GET" and path == "/api/me":
                    result, status = {"user": user}, 200
                elif method == "POST" and path == "/api/logout":
                    fields(data, [])
                    con.execute("DELETE FROM sessions WHERE token_hash=?", (self.token_hash(),))
                    result, status = {"ok": True}, 200
                elif method == "GET" and path == "/api/requests":
                    rows = con.execute("SELECT r.id,r.title,r.status,r.created_at,r.updated_at,u.label AS owner_label FROM requests r JOIN users u ON u.id=r.user_id WHERE (?='operator' OR r.user_id=?) ORDER BY r.updated_at DESC,r.id DESC", (user["role"], user["id"])).fetchall()
                    result, status = {"requests": [dict(r) for r in rows]}, 200
                elif method == "POST" and path == "/api/requests":
                    if user["role"] != "client":
                        raise ApiError(403, "Новые заявки создаёт клиент.")
                    fields(data, ["title", "body"])
                    title, body = clean(data, "title", 3, 80), clean(data, "body", 10, 2000)
                    now = int(time.time())
                    rid = con.execute("INSERT INTO requests(user_id,title,body,created_at,updated_at) VALUES(?,?,?,?,?)", (user["id"],title,body,now,now)).lastrowid
                    con.execute("INSERT INTO history(request_id,actor_id,status,created_at) VALUES(?,?,?,?)", (rid,user["id"],"new",now))
                    result, status = {"id": rid}, 201
                elif re.fullmatch(r"/api/requests/[1-9][0-9]*(/(messages|status))?", path):
                    rid = int(path.split("/")[3])
                    if rid > 9223372036854775807:
                        raise ApiError(404, "Заявка недоступна или не существует.")
                    request = self.accessible_request(con, rid, user)
                    if method == "GET" and path == f"/api/requests/{rid}":
                        messages = con.execute("SELECT m.id,m.text,m.created_at,u.label AS author_label,u.role AS author_role FROM messages m JOIN users u ON u.id=m.author_id WHERE request_id=? ORDER BY m.id", (rid,)).fetchall()
                        history = con.execute("SELECT h.status,h.created_at,u.label AS actor_label FROM history h JOIN users u ON u.id=h.actor_id WHERE request_id=? ORDER BY h.id", (rid,)).fetchall()
                        result, status = {"request":request,"messages":[dict(m) for m in messages],"history":[dict(h) for h in history]}, 200
                    elif method == "POST" and path.endswith("/messages"):
                        fields(data, ["text"])
                        text = clean(data, "text", 1, 1000)
                        now = int(time.time())
                        con.execute("BEGIN IMMEDIATE")
                        # Recheck terminal state after acquiring the write lock.
                        request = self.accessible_request(con, rid, user)
                        if request["status"] == "done":
                            raise ApiError(409, "Заявка завершена. Переписка доступна для чтения.")
                        mid = con.execute("INSERT INTO messages(request_id,author_id,text,created_at) VALUES(?,?,?,?)", (rid,user["id"],text,now)).lastrowid
                        con.execute("UPDATE requests SET updated_at=? WHERE id=?", (now,rid))
                        result, status = {"id":mid}, 201
                    elif method == "POST" and path.endswith("/status"):
                        fields(data, ["status"])
                        if user["role"] != "operator":
                            raise ApiError(403, "Статус меняет оператор.")
                        wanted = data.get("status")
                        if not isinstance(wanted, str) or wanted not in STATUSES:
                            raise ApiError(400, "Выберите существующий статус.", "status")
                        con.execute("BEGIN IMMEDIATE")
                        request = self.accessible_request(con, rid, user)
                        if NEXT.get(request["status"]) != wanted:
                            raise ApiError(409, "Разрешён только следующий шаг: Новая → В работе → Готово.")
                        now = int(time.time())
                        con.execute("UPDATE requests SET status=?,updated_at=? WHERE id=?", (wanted,now,rid))
                        con.execute("INSERT INTO history(request_id,actor_id,status,created_at) VALUES(?,?,?,?)", (rid,user["id"],wanted,now))
                        result, status = {"ok":True}, 200
                    else:
                        raise ApiError(404, "Такого действия нет.")
                elif method == "GET" and path == "/api/users":
                    result, status = self.list_users(con, user), 200
                elif method == "POST" and re.fullmatch(r"/api/users/[1-9][0-9]*/(role|delete)", path):
                    target_id = int(path.split("/")[3])
                    if path.endswith("/role"):
                        result, status = self.change_role(con, user, target_id, data), 200
                    else:
                        result, status = self.delete_user(con, user, target_id, data), 200
                else:
                    raise ApiError(404, "Такого действия нет.")
            cookie = "portal_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0" if path == "/api/logout" else None
            return self.reply(status, result, cookie)
        if method != "GET":
            raise ApiError(404, "Такого действия нет.")
        allowed = {"/":"index.html", "/app.js":"app.js", "/style.css":"style.css", "/operator":"operator.html", "/operator.js":"operator.js"}
        name = allowed.get(path)
        if not name or not (self.server.web/name).is_file():
            raise ApiError(404, "Страница не найдена.")
        content = (self.server.web/name).read_bytes()
        mime = "text/html" if name.endswith("html") else "text/css" if name.endswith("css") else "text/javascript"
        self.send_response(200)
        self.common(mime+"; charset=utf-8", len(content))
        self.end_headers()
        self.wfile.write(content)

    def serve(self, method):
        try:
            self.dispatch(method)
        except ApiError as error:
            self.reply(error.status, {"error":error.message, **({"field":error.field} if error.field else {})})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.reply(500, {"error":"Сервер не смог выполнить запрос. Повторите позже."})

    def do_GET(self): self.serve("GET")
    def do_POST(self): self.serve("POST")
    def do_PUT(self): self.reply(405, {"error":"Такой способ запроса не поддерживается."})
    do_DELETE = do_PUT
    do_PATCH = do_PUT


def main():
    parser = argparse.ArgumentParser(description="Локальная серверная основа клиентского портала")
    parser.add_argument("--port", type=int, default=8775)
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent/"runtime")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("Порт должен быть от 1024 до 65535.")
    db = args.data_dir/"portal.sqlite3"
    if not db.exists():
        print("Первый запуск. Создадим три вымышленных учебных входа: client-a, client-b, operator.")
        print("Придумайте отдельный учебный пароль от 10 символов для этих трёх входов.")
        print("Символы при вводе скрыты. Не используйте пароль от настоящих аккаунтов.")
        password = getpass.getpass("Учебный пароль: ")
        confirm = getpass.getpass("Повторите пароль: ")
        if not hmac.compare_digest(password.encode('utf-8'), confirm.encode('utf-8')):
            parser.error("Пароли различаются. Запустите команду ещё раз.")
        try:
            initialize(db, password)
        except ValueError as error:
            parser.error(str(error))
        del password, confirm
    else:
        # Существующая база: добавляем новые таблицы, не теряя данные.
        with connect(db) as con:
            migrate(con)
    try:
        server = PortalServer(("127.0.0.1", args.port), db, Path(__file__).resolve().parent/"web")
    except OSError:
        parser.error("Порт занят. Запустите с --port 8776 и используйте новый адрес.")
    print(f"Учебный портал: {server.origin}")
    print(f"Готовое окно оператора: {server.origin}/operator")
    print("Только на этом компьютере. Остановка: Ctrl+C. Данные сохраняются в runtime.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
