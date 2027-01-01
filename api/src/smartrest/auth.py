"""Funcionários, sessões de login e permissões."""

import hashlib
import hmac
import re
import secrets
import time

from .config import Settings
from .db import Db, now
from .domain import DomainError

ITERATIONS = 100_000           # máximo que a Cloudflare aceita em PBKDF2
ACCESS_SECONDS = 3600          # depois pede-se outro com o refresh_token
REFRESH_SECONDS = 30 * 86400
MAX_FAILURES, LOCK_SECONDS = 5, 300

SERVICE = {"role": "service", "employee_id": None, "login_id": None}  # quem usa a API_KEY
# Um empregado de mesa consulta tudo, mas não gere a IA, as trocas de ingredientes nem as contas.
MANAGER_WRITES = re.compile(r"/api/dishes/.*|/api/v1/restaurants/[^/]+/ai/.*")
MANAGER_ONLY = re.compile(r"/api/v1/restaurants/[^/]+/employees(/.*)?")


async def derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    """PBKDF2-SHA256. Nos Workers é substituída pela da Web Crypto (ver entry.py)."""
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)


def key_is_valid(settings: Settings, key: str | None) -> bool:
    """Sem API_KEY configurada nada é aceite, para uma API publicada nunca ficar aberta."""
    return bool(settings.api_key and key) and hmac.compare_digest(
        settings.api_key.encode(), key.encode())


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def identify(db: Db, settings: Settings, token: str | None) -> dict | None:
    """Quem faz o pedido: a API_KEY, um funcionário com sessão válida ou ninguém."""
    if key_is_valid(settings, token):
        return SERVICE
    return token and db.read(lambda tx: tx.one(
        "SELECT l.login_id, e.employee_id, e.name, e.email, e.role FROM logins l"
        " JOIN employees e USING (employee_id)"
        " WHERE l.access_hash = ? AND l.access_expires > ? AND e.active = 1", digest(token), time.time()))


def may(who: dict, method: str, path: str) -> bool:
    if who["role"] != "waiter":
        return True
    return not (MANAGER_ONLY.fullmatch(path)
                or method not in ("GET", "HEAD") and MANAGER_WRITES.fullmatch(path))


def employee_view(row: dict, settings: Settings) -> dict:
    return {**{k: row[k] for k in ("employee_id", "name", "email", "role")},
            "restaurant_id": settings.restaurant_id}


async def hash_password(password: str, derive) -> str:
    salt = secrets.token_bytes(16)
    return f"{ITERATIONS}${salt.hex()}${(await derive(password, salt, ITERATIONS)).hex()}"


async def log_in(db: Db, email: str, password: str, derive) -> dict:
    """Valida a password e abre uma sessão. Devolve o funcionário e os tokens."""
    def attempt(tx):
        # A tentativa conta antes de ser verificada, para muitas ao mesmo tempo não fugirem ao limite.
        tx.all("DELETE FROM login_attempts WHERE last_at < ?", time.time() - LOCK_SECONDS)
        failures = tx.value("SELECT failures FROM login_attempts WHERE email = ?", email) or 0
        if failures >= MAX_FAILURES:
            return None
        tx.all("INSERT OR REPLACE INTO login_attempts VALUES (?,?,?)", email, failures + 1, time.time())
        return tx.one("SELECT * FROM employees WHERE email = ? AND active = 1", email) or {}

    row = db.write(attempt)
    if row is None:
        raise DomainError(429, "too_many_attempts", "Demasiadas tentativas. Espera uns minutos.",
                          retry_after_seconds=LOCK_SECONDS)
    # Sem conta faz-se o mesmo cálculo, para o tempo de resposta não revelar que emails existem.
    iterations, salt, expected = (row.get("password_hash") or f"{ITERATIONS}${'00' * 16}$").split("$")
    found = (await derive(password, bytes.fromhex(salt), int(iterations))).hex()
    if not hmac.compare_digest(found, expected):
        raise DomainError(401, "invalid_credentials", "Email ou password errados.")

    def open_login(tx):
        tx.all("DELETE FROM login_attempts WHERE email = ?", email)
        tx.all("DELETE FROM logins WHERE refresh_expires < ?", time.time())
        login_id = tx.value("INSERT INTO logins (employee_id, created_at) VALUES (?,?) RETURNING login_id",
                            row["employee_id"], now())
        return issue_tokens(tx, login_id)
    return {**db.write(open_login), "employee": row}


def issue_tokens(tx, login_id: int) -> dict:
    """Tokens novos para uma sessão; os anteriores deixam de valer. Só se guarda o resumo deles."""
    access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    tx.all("UPDATE logins SET access_hash = ?, access_expires = ?, refresh_hash = ?, refresh_expires = ?"
           " WHERE login_id = ?", digest(access), time.time() + ACCESS_SECONDS, digest(refresh),
           time.time() + REFRESH_SECONDS, login_id)
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
            "refresh_token": refresh, "refresh_expires_in": REFRESH_SECONDS}


def refresh(db: Db, token: str) -> dict:
    def work(tx):
        row = tx.one("SELECT l.login_id, e.* FROM logins l JOIN employees e USING (employee_id)"
                     " WHERE l.refresh_hash = ? AND l.refresh_expires > ? AND e.active = 1",
                     digest(token), time.time())
        if not row:
            raise DomainError(401, "invalid_refresh_token", "A sessão terminou. É preciso entrar de novo.")
        return {**issue_tokens(tx, row["login_id"]), "employee": row}
    return db.write(work)


def log_out(tx, where: str, value: int) -> None:
    """Termina as sessões e desliga os WebSockets abertos com elas."""
    for row in tx.all(f"DELETE FROM logins WHERE {where} = ? RETURNING login_id", value):
        tx.emit("login.closed", row)
