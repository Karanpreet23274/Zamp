"""Security building blocks: headers, admin sessions + CSRF, password hashing, upload validation, rate limiting."""
from __future__ import annotations

import hmac
import io
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.middleware.base import BaseHTTPMiddleware

from .config import get_settings

settings = get_settings()

# ------------------------------------------------------------------ rate limiting
def _valid_ip(value: str | None) -> str | None:
    import ipaddress

    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(request: Request) -> str:
    """Client IP for rate limiting that a caller cannot forge.

    X-Forwarded-For's left-most entry is whatever the client sent, so trusting it lets anyone dodge
    the limits by inventing a new IP per request. Instead:
      1. the CDN's own header (Cloudflare's CF-Connecting-IP on Render), which the edge overwrites;
      2. else the right-most X-Forwarded-For entry, appended by the nearest proxy, not the client;
      3. else the socket peer.
    """
    trusted = settings.trusted_client_ip_header
    if trusted:
        ip = _valid_ip(request.headers.get(trusted))
        if ip:
            return ip
    xff = request.headers.get("x-forwarded-for")
    if xff:
        ip = _valid_ip(xff.split(",")[-1])
        if ip:
            return ip
    return get_remote_address(request)


limiter = Limiter(key_func=client_ip, default_limits=[settings.rate_limit_default])

# ------------------------------------------------------------------ security headers
# Fonts (Geist) come from Google Fonts: its stylesheet host and its font-file host are the only outside origins.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; img-src 'self' data:; "
       "font-src 'self' https://fonts.gstatic.com; "
       "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if settings.is_prod:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        elif request.url.path.startswith("/static/") or not request.url.path.startswith("/api/"):
            # Revalidate with ETag on every load so a redeploy never leaves users on stale JS/CSS.
            h.setdefault("Cache-Control", "no-cache")
        return response


# ------------------------------------------------------------------ passwords
_ph = PasswordHasher()  # argon2id with library-recommended parameters


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str) -> bool:
    stored = settings.admin_password_hash.get_secret_value() if settings.admin_password_hash else None
    if not stored:
        _ph.hash(password)  # spend similar time so a missing hash isn't distinguishable by timing
        return False
    try:
        return _ph.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


# ------------------------------------------------------------------ admin session + CSRF
COOKIE = "ia_session"
_serializer = URLSafeTimedSerializer(settings.session_secret.get_secret_value(), salt="admin-session")


def new_csrf() -> str:
    return secrets.token_urlsafe(32)


def issue_session(response: Response, csrf: str) -> None:
    token = _serializer.dumps({"admin": True, "csrf": csrf})
    response.set_cookie(COOKIE, token, max_age=settings.session_max_age_s, httponly=True,
                        secure=settings.is_prod, samesite="strict", path="/")


def clear_session(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=settings.is_prod, httponly=True, samesite="strict")


def read_session(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    try:
        data = _serializer.loads(token, max_age=settings.session_max_age_s)
    except (BadSignature, SignatureExpired):
        return None
    return data if isinstance(data, dict) and data.get("admin") is True else None


async def require_admin(request: Request) -> dict:
    """Dependency for every admin route: valid session AND matching CSRF header on state-changing requests."""
    sess = read_session(request)
    if sess is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in as admin to do this.")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(sent, sess.get("csrf", "")):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Security check failed. Refresh the page and try again.")
    return sess


# ------------------------------------------------------------------ uploads
MAGIC = {
    b"%PDF-": "application/pdf",
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
}
ALLOWED_EXT = {".pdf", ".png", ".jpg", ".jpeg"}


def sniff_media_type(data: bytes) -> str | None:
    for magic, mt in MAGIC.items():
        if data.startswith(magic):
            return mt
    return None


def validate_upload(filename: str, data: bytes) -> str:
    """Return the verified media type or raise a 400/413 with a message that tells the user how to fix it."""
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if not data:
        raise HTTPException(400, "The file is empty. Choose a PDF, PNG or JPG invoice.")
    if len(data) > max_bytes:
        raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB. Compress it or upload a smaller scan.")
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    media_type = sniff_media_type(data)
    if ext not in ALLOWED_EXT or media_type is None:
        raise HTTPException(400, "Unsupported file. Upload a PDF, PNG or JPG invoice.")
    if (ext == ".pdf") != (media_type == "application/pdf"):
        raise HTTPException(400, "The file extension doesn't match its contents. Re-export the invoice and try again.")
    if media_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise HTTPException(400, "This PDF is password-protected. Upload an unlocked copy.")
            if len(reader.pages) > settings.max_pdf_pages:
                raise HTTPException(400, f"PDF has more than {settings.max_pdf_pages} pages. Upload one invoice at a time.")
        except PdfReadError as e:
            raise HTTPException(400, "This PDF is damaged and can't be opened. Re-export it and try again.") from e
    return media_type


def safe_display_name(filename: str) -> str:
    """Keep only a harmless display name (never used as a filesystem path)."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in name if ch.isalnum() or ch in "._- ()")
    return (cleaned or "invoice")[:120]
