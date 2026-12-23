"""Firm branding: logo (stored in the database) plus the name and accent color kept in config.

Only PNG, JPEG and WebP logos are accepted, checked by their bytes rather than the name or the browser's word.
SVG is refused on purpose: it can carry script. The logo is public (the sign-in page shows it), so it must not
contain anything confidential.
"""
import base64
import hashlib

from . import config, db

MAX_BYTES = 512 * 1024
_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}


def sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def set_logo(data: bytes) -> str:
    if not data:
        raise ValueError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise ValueError(f"Logo must be under {MAX_BYTES // 1024} KB. Export a smaller PNG (about 400 px wide is plenty).")
    kind = sniff(data)
    if not kind:
        raise ValueError("Logo must be a PNG, JPEG or WebP image. (SVG isn't accepted because it can contain script.)")
    ver = hashlib.sha256(data).hexdigest()[:12]
    db.set_setting("brand.logo", base64.b64encode(data).decode())
    db.set_setting("brand.logo_type", _TYPES[kind])
    db.set_setting("brand.logo_ver", ver)
    return ver


def clear_logo() -> bool:
    had = db.get_setting("brand.logo") is not None
    for k in ("brand.logo", "brand.logo_type", "brand.logo_ver"):
        db.set_setting(k, None)
    return had


def logo() -> tuple[bytes, str] | None:
    b = db.get_setting("brand.logo")
    if not b:
        return None
    return base64.b64decode(b), db.get_setting("brand.logo_type") or "image/png"


def logo_data_uri() -> str | None:
    """For invoices: embedded so a saved or printed invoice keeps its logo."""
    b = db.get_setting("brand.logo")
    return f"data:{db.get_setting('brand.logo_type') or 'image/png'};base64,{b}" if b else None


def public() -> dict:
    """What anyone may see, including the sign-in page: name, color, logo URL."""
    ver = db.get_setting("brand.logo_ver")
    return {"name": config.get("FIRM_NAME") if config.source("FIRM_NAME") != "default" else None,
            "color": config.get("BRAND_COLOR") or None,
            "logo": f"/api/branding/logo?v={ver}" if ver else None,
            "product": "Briefhour"}
