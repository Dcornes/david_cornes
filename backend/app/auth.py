"""Signing in to the trading screen on the live site: one account (mine), a password and a 6-digit
code from an authenticator app (TOTP, RFC 6238).

Settings (in the server's environment, never in the repository; make them with
backend/scripts/make_login.py):
- LOGIN_PASSWORD_HASH: the password's scrypt hash ("scrypt$n$r$p$salt$hash", base64 parts);
- LOGIN_TOTP_SECRET: the authenticator app's secret (base32).

Sign-in is required on Render (which sets RENDER), or anywhere with LOGIN_REQUIRED=1; a local
server is open as before. Without both settings nobody can sign in, and nothing that needs it works.

- A session is a random token in an HttpOnly, SameSite=Strict cookie (Secure, and named
  "__Host-session", on Render), kept in memory for SESSION_HOURS: signing out ends it, and so does
  the server restarting.
- Each code works once (a code just used is refused), and the one before or after it is allowed for
  clock drift.
- After MAX_FAILURES wrong sign-ins from one address in LOCKOUT_SECONDS, that address can't try again
  until it's that long since its first; all addresses together get MAX_FAILURES_ALL.
- Changes (anything but GET, HEAD or OPTIONS) from another site are refused: their Origin header (or
  Referer) must be this site.
"""

import base64
import hashlib
import hmac
import logging
import os
import secrets
import struct
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

log = logging.getLogger(__name__)

SESSION_HOURS = 12
MAX_FAILURES = 5  # wrong sign-ins from one address before it's locked out
MAX_FAILURES_ALL = 20  # from every address together
LOCKOUT_SECONDS = 15 * 60
TOTP_STEP = 30
TOTP_DIGITS = 6
SCRYPT = {"n": 2**15, "r": 8, "p": 1}

router = APIRouter(prefix="/api/auth", tags=["auth"])

_sessions: dict[str, float] = {}  # token -> when it ends (time.time())
_failures: dict[str, list[float]] = {}  # address -> when each recent wrong sign-in was
_last_counter = -1  # the latest code's time step used: it can't be used again


def required() -> bool:
    """Whether signing in is needed: on Render, or with LOGIN_REQUIRED=1."""
    return bool(os.environ.get("RENDER")) or os.environ.get("LOGIN_REQUIRED") == "1"


def configured() -> bool:
    """Whether the password hash and the authenticator secret are both set."""
    return bool(os.environ.get("LOGIN_PASSWORD_HASH", "").strip() and os.environ.get("LOGIN_TOTP_SECRET", "").strip())


def secure() -> bool:
    return bool(os.environ.get("RENDER"))


def cookie_name() -> str:
    return "__Host-session" if secure() else "session"


# --- Passwords ---

def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, maxmem=128 * 1024 * 1024, dklen=32, **SCRYPT)
    b64 = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${b64(salt)}${b64(digest)}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.strip().split("$")
        if kind != "scrypt":
            return False
        expected = base64.b64decode(digest)
        found = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                               maxmem=128 * 1024 * 1024, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(found, expected)


# --- Authenticator codes (TOTP) ---

def totp(secret: str, counter: int, digits: int = TOTP_DIGITS) -> str:
    """The code for a time step (RFC 4226/6238, HMAC-SHA1)."""
    key = base64.b32decode(secret.strip().replace(" ", "").upper() + "=" * (-len(secret.strip().replace(" ", "")) % 8))
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**digits).zfill(digits)


def check_code(code: str, secret: str, now: float | None = None) -> int | None:
    """The time step a code is for (this one, or the one before or after), or None if it's wrong."""
    code = code.strip().replace(" ", "")
    if not code.isdigit() or len(code) != TOTP_DIGITS:
        return None
    counter = int((time.time() if now is None else now) // TOTP_STEP)
    for step in (counter, counter - 1, counter + 1):
        if hmac.compare_digest(totp(secret, step), code):
            return step
    return None


# --- Lockout ---

def client_address(request: Request) -> str:
    """The caller's address: on Render the last one its proxy added to X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if secure() and forwarded:
        return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _recent(times: list[float], now: float) -> list[float]:
    return [t for t in times if now - t < LOCKOUT_SECONDS]


def locked_for(address: str, now: float | None = None) -> float:
    """Seconds until an address may try again (0 if it may now)."""
    now = time.time() if now is None else now
    mine = _recent(_failures.get(address, []), now)
    everyone = sorted(t for times in _failures.values() for t in _recent(times, now))
    waits = []
    if len(mine) >= MAX_FAILURES:
        waits.append(LOCKOUT_SECONDS - (now - mine[0]))
    if len(everyone) >= MAX_FAILURES_ALL:
        waits.append(LOCKOUT_SECONDS - (now - everyone[-MAX_FAILURES_ALL]))
    return max([0.0, *waits])


def _fail(address: str, now: float) -> None:
    _failures[address] = [*_recent(_failures.get(address, []), now), now]


# --- Sessions ---

def signed_in(request: Request) -> bool:
    token = request.cookies.get(cookie_name())
    if not token:
        return False
    ends = _sessions.get(token)
    if ends is None or ends < time.time():
        _sessions.pop(token, None)
        return False
    return True


def same_site(request: Request) -> bool:
    """Whether a request comes from this site (its Origin, or else its Referer, is this host)."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return False
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    return urlsplit(source).netloc == host


def require_login(request: Request) -> None:
    """A route dependency: where signing in is required, refuse anyone not signed in (401), and
    changes from another site (403)."""
    if not required():
        return
    if not signed_in(request):
        raise HTTPException(401, "Sign in first")
    if request.method not in ("GET", "HEAD", "OPTIONS") and not same_site(request):
        raise HTTPException(403, "That request didn't come from this site")


class LoginRequest(BaseModel):
    password: str
    code: str


@router.get("/me")
def me(request: Request) -> dict:
    """Whether signing in is needed here, whether it's set up, and whether this browser is signed in."""
    return {"required": required(), "configured": configured(), "signed_in": not required() or signed_in(request)}


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response) -> dict:
    global _last_counter
    if not same_site(request):
        raise HTTPException(403, "That request didn't come from this site")
    if not configured():
        raise HTTPException(503, "Signing in isn't set up on this server (see backend/scripts/make_login.py)")
    address = client_address(request)
    now = time.time()
    wait = locked_for(address, now)
    if wait > 0:
        raise HTTPException(429, f"Too many wrong tries: try again in {int(wait // 60) + 1} min")
    password_ok = check_password(body.password, os.environ["LOGIN_PASSWORD_HASH"])
    counter = check_code(body.code, os.environ["LOGIN_TOTP_SECRET"], now)
    if not password_ok or counter is None or counter <= _last_counter:
        _fail(address, now)
        log.warning("A wrong sign-in from %s", address)
        raise HTTPException(401, "Wrong password or code")
    _last_counter = counter
    _failures.pop(address, None)
    token = secrets.token_urlsafe(32)
    _sessions[token] = now + SESSION_HOURS * 3600
    for old in [t for t, ends in _sessions.items() if ends < now]:
        del _sessions[old]
    response.set_cookie(cookie_name(), token, max_age=SESSION_HOURS * 3600, httponly=True, secure=secure(),
                        samesite="strict", path="/")
    log.info("Signed in from %s", address)
    return {"signed_in": True}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    if not same_site(request):
        raise HTTPException(403, "That request didn't come from this site")
    token = request.cookies.get(cookie_name())
    if token:
        _sessions.pop(token, None)
    response.delete_cookie(cookie_name(), path="/", secure=secure(), httponly=True, samesite="strict")
    return {"signed_in": False}
