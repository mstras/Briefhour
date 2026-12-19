"""Firm-wide mail settings an administrator manages in the app (Settings → Mail setup).

Precedence: a value saved in the app → the environment variable of the same name → the built-in default.
So existing .env files keep working, and nothing has to be restarted after a change in the app.
Secrets are stored encrypted and are never sent back to the browser.
"""
import os
import re
import sqlite3

from . import crypto, db

_GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_DOMAIN = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
_EMAIL = r"[^@\s,]+@" + _DOMAIN


def _csv(v: str) -> list[str]:
    return [x.strip() for x in v.replace(";", ",").replace("\n", ",").split(",") if x.strip()]


def _v_ms_client(v):
    if not re.fullmatch(_GUID, v):
        raise ValueError("Microsoft application (client) ID looks like 1b2c3d4e-0000-1111-2222-333344445555.")
    return v.lower()


def _v_tenant(v):
    if v.lower() in ("organizations", "consumers", "common") or re.fullmatch(_GUID, v) or re.fullmatch(_DOMAIN, v.lower()):
        return v
    raise ValueError("Tenant is organizations, consumers, common, a tenant ID, or a domain such as smithlaw.com.")


def _v_google_client(v):
    if not v.endswith(".apps.googleusercontent.com") or not re.fullmatch(r"[A-Za-z0-9._-]+", v):
        raise ValueError("Google client ID ends in .apps.googleusercontent.com.")
    return v


def _v_secret(v):
    if len(v) > 500 or any(c.isspace() for c in v):
        raise ValueError("That doesn't look like a client secret (no spaces; paste it exactly).")
    return v


def _v_url(v):
    m = re.fullmatch(r"(https?)://([A-Za-z0-9.-]+(?::\d{1,5})?)/?", v, re.I)
    if not m:
        raise ValueError("Public address is just the scheme and host, e.g. https://billing.smithlaw.com (no path).")
    return f"{m.group(1).lower()}://{m.group(2).lower()}"


def _v_domains(v):
    out = [d.lower().lstrip("@") for d in _csv(v)]
    bad = [d for d in out if not re.fullmatch(_DOMAIN, d)]
    if bad:
        raise ValueError(f"Not a domain: {', '.join(bad)}")
    return ", ".join(out)


def _v_emails(v):
    out = [a.lower() for a in _csv(v)]
    bad = [a for a in out if not re.fullmatch(_EMAIL, a)]
    if bad:
        raise ValueError(f"Not an email address: {', '.join(bad)}")
    return ", ".join(out)


def _v_pattern(v):
    pats = [p.strip() for p in v.split(";") if p.strip()]
    if not pats or any("{client}" not in p for p in pats):
        raise ValueError("Each folder pattern needs {client}, e.g. Clients/{client}/{matter}.")
    if len(v) > 500:
        raise ValueError("Folder pattern is too long.")
    return "; ".join(pats)


def _v_bool(v):
    if str(v).lower() in ("1", "true", "on", "yes"):
        return "1"
    if str(v).lower() in ("0", "false", "off", "no"):
        return "0"
    raise ValueError("Expected on or off.")


def _v_poll(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError("Check-for-mail interval is a number of seconds.")
    if not 30 <= n <= 86400:
        raise ValueError("Check-for-mail interval must be between 30 seconds and 24 hours.")
    return str(n)


FIELDS = {
    # Microsoft 365 / Outlook.com
    "MS_SIGNIN_ENABLED": dict(section="microsoft", label="Offer Microsoft sign-in", default="1", check=_v_bool, kind="bool",
                              help="Off: people can't choose Microsoft 365 / Outlook.com, and mailboxes already using it pause until it's back on."),
    "MS_CLIENT_ID": dict(section="microsoft", label="Application (client) ID", default="", check=_v_ms_client,
                         help="From your Entra app registration (public client flows on, IMAP.AccessAsUser.All delegated)."),
    "MS_TENANT": dict(section="microsoft", label="Tenant", default="organizations", check=_v_tenant,
                      help="organizations = work or school accounts; consumers = Outlook.com; or your tenant ID or domain."),
    # Google / Gmail
    "GOOGLE_SIGNIN_ENABLED": dict(section="google", label="Offer Google sign-in", default="1", check=_v_bool, kind="bool",
                                  help="Off: people can't choose Google / Gmail, and mailboxes already using it pause until it's back on."),
    "GOOGLE_CLIENT_ID": dict(section="google", label="Client ID", default="", check=_v_google_client,
                             help="Google Cloud → Google Auth Platform → Clients, type Web application."),
    "GOOGLE_CLIENT_SECRET": dict(section="google", label="Client secret", default="", check=_v_secret, secret=True,
                                 help="Stored encrypted; never shown again."),
    "PUBLIC_URL": dict(section="google", label="PointOne's public address", default="", check=_v_url,
                       help="The https:// address people use to open PointOne. Google sends them back here."),
    # Firm rules
    "FIRM_DOMAINS": dict(section="firm", label="Firm email domains", default="", check=_v_domains,
                         help="Mail from these domains is internal and never treated as a client."),
    "OWN_ADDRESSES": dict(section="firm", label="Other firm addresses", default="", check=_v_emails,
                          help="Shared or personal addresses that belong to the firm (info@, a partner's Gmail)."),
    "FOLDER_PATTERN": dict(section="firm", label="Folder pattern", default="Clients/{client}/{matter}", check=_v_pattern,
                           help="Folders or labels matching this name a client and matter. Several patterns: separate with ;"),
    "FOLDER_AUTO_CREATE": dict(section="firm", label="Create clients from folder names", default="1", check=_v_bool, kind="bool",
                               help="Off: folders only match clients and matters that already exist."),
    "IMAP_POLL_SECONDS": dict(section="firm", label="Check for new mail every (seconds)", default="120", check=_v_poll, kind="int",
                              help="Applies to every mailbox. Between 30 and 86400."),
}
_PREFIX = "cfg."


def _env(key: str) -> str | None:
    if key == "GOOGLE_CLIENT_SECRET" and os.environ.get("GOOGLE_CLIENT_SECRET_FILE"):
        try:
            with open(os.environ["GOOGLE_CLIENT_SECRET_FILE"]) as f:
                return f.read().strip() or None
        except OSError:
            return None
    v = os.environ.get(key)
    return v.strip() if v and v.strip() else None


def _stored(key: str) -> str | None:
    try:
        v = db.get_setting(_PREFIX + key)
    except sqlite3.OperationalError:   # no database yet (command-line tools, first start): use .env / defaults
        return None
    if v is None:
        return None
    return crypto.dec(v) if FIELDS[key].get("secret") else v


def get(key: str, default: str | None = None) -> str:
    v = _stored(key)
    if v is None:
        v = _env(key)
    if v is None:
        v = FIELDS[key]["default"] if default is None else default
    return v


def source(key: str) -> str:
    if _stored(key) is not None:
        return "app"
    return "environment" if _env(key) is not None else "default"


def set_many(values: dict, clear: list[str] | tuple = ()) -> list[str]:
    """Validate everything first, then save. Returns the keys that changed. A blank value means 'not set in the app'
    (fall back to the environment or default); for secrets a blank value means 'keep what is stored'."""
    for k in list(values) + list(clear):
        if k not in FIELDS:
            raise ValueError(f"Unknown setting {k}")
    cleaned = {}
    for k, v in values.items():
        v = "" if v is None else str(v).strip()
        if v == "":
            if not FIELDS[k].get("secret"):
                cleaned[k] = None
            continue
        cleaned[k] = FIELDS[k]["check"](v)
    for k in clear:
        cleaned[k] = None
    changed = []
    for k, v in cleaned.items():
        before = _stored(k)
        if v == before:
            continue
        db.set_setting(_PREFIX + k, None if v is None else (crypto.enc(v) if FIELDS[k].get("secret") else v))
        changed.append(k)
    return changed


METHOD_SWITCH = {"xoauth2_ms": ("MS_SIGNIN_ENABLED", "Microsoft 365 / Outlook.com"),
                 "xoauth2_google": ("GOOGLE_SIGNIN_ENABLED", "Google / Gmail")}


def method_allowed(auth: str | None) -> bool:
    """Whether the administrator offers this mailbox sign-in method. Password / app password is always available."""
    sw = METHOD_SWITCH.get((auth or "password").lower())
    return sw is None or get(sw[0]) == "1"


def method_off_message(auth: str | None) -> str:
    name = METHOD_SWITCH.get((auth or "").lower(), (None, "This sign-in"))[1]
    return f"{name} sign-in has been turned off by your administrator. Choose another sign-in under Settings → My account."


def describe() -> list[dict]:
    """For the admin screen: never includes a secret's value."""
    out = []
    for k, f in FIELDS.items():
        secret = bool(f.get("secret"))
        val = get(k)
        out.append({"key": k, "section": f["section"], "label": f["label"], "help": f["help"],
                    "kind": "secret" if secret else f.get("kind", "text"), "default": f["default"],
                    "value": None if secret else val, "is_set": bool(val), "source": source(k),
                    "env_value": None if secret else _env(k)})
    return out
