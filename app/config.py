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


def _plain(maxlen: int, multiline: bool = False):
    def check(v):
        v = v.replace("\r\n", "\n")
        if len(v) > maxlen:
            raise ValueError(f"Keep it under {maxlen} characters.")
        if any(ord(c) < 32 and not (multiline and c == "\n") for c in v):
            raise ValueError("Remove control characters.")
        return v
    return check


def _v_email(v):
    if not re.fullmatch(_EMAIL, v.lower()):
        raise ValueError("Not an email address.")
    return v


def _luminance(hexcolor: str) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hexcolor[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def _v_color(v):
    v = v.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        v = "#" + "".join(c * 2 for c in v[1:])
    if not re.fullmatch(r"#[0-9a-f]{6}", v):
        raise ValueError("Accent color is a hex color such as #1f4e79.")
    if 1.05 / (_luminance(v) + 0.05) < 3:   # white button text must stay readable (WCAG 3:1 for UI)
        raise ValueError("That color is too light for white button text. Choose a darker shade.")
    return v


def _v_days(v):
    if not re.fullmatch(r"\d{1,3}", v) or int(v) > 365:
        raise ValueError("Days until due is a number from 0 to 365.")
    return str(int(v))


def _v_pay_url(v):
    from urllib.parse import urlsplit
    u = urlsplit(re.sub(r"\{(number|amount)\}", "0", v))
    if u.scheme != "https" or not u.hostname or u.username or any(c in v for c in ' "<>\\') or "{" in u.geturl() or len(v) > 500 \
            or any(ord(c) < 33 for c in v) or "{" in v.split("/")[2]:
        raise ValueError("Payment link must be an https:// address. It may contain {number} and {amount}.")
    return v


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
    "PUBLIC_URL": dict(section="google", label="Briefhour's public address", default="", check=_v_url,
                       help="The https:// address people use to open Briefhour. Google sends them back here."),
    # Firm rules
    "FIRM_DOMAINS": dict(section="firm", label="Firm email domains", default="", check=_v_domains,
                         help="Mail from these domains is internal and never treated as a client."),
    "OWN_ADDRESSES": dict(section="firm", label="Other firm addresses", default="", check=_v_emails,
                          help="Shared or personal addresses that belong to the firm (info@, a partner's Gmail)."),
    "FOLDER_PATTERN": dict(section="firm", label="Folder pattern", default="Clients/{client}/{matter}", check=_v_pattern,
                           help="Folders or labels matching this name a client and matter. Several patterns: separate with ;"),
    "FOLDER_AUTO_CREATE": dict(section="firm", label="Create clients from folder names", default="1", check=_v_bool, kind="bool",
                               help="Off: folders only match clients and matters that already exist."),
    # Firm & branding (also printed on invoices)
    "FIRM_NAME": dict(section="branding", label="Firm name", default="Law Office", check=_plain(80),
                      help="Shown at the top left, on the sign-in page and on invoices."),
    "BRAND_COLOR": dict(section="branding", label="Accent color", default="", check=_v_color, kind="color",
                        help="Buttons, links and highlights. Leave blank for Briefhour green."),
    "FIRM_ADDRESS": dict(section="branding", label="Address", default="", check=_plain(300, True), kind="textarea",
                         help="Printed on invoices."),
    "FIRM_PHONE": dict(section="branding", label="Phone", default="", check=_plain(40), help="Printed on invoices."),
    "FIRM_EMAIL": dict(section="branding", label="Billing email", default="", check=_v_email, help="Printed on invoices."),
    "PAYMENT_TERMS": dict(section="branding", label="Payment terms", default="Due upon receipt", check=_plain(120),
                          help="Printed on invoices."),
    "PAYMENT_DAYS": dict(section="branding", label="Days until a bill is due", default="30", check=_v_days, kind="int",
                         help="Used to show what's overdue. If you set it, the due date is printed on new invoices."),
    "PAYMENT_URL": dict(section="branding", label="Online payment link", default="", check=_v_pay_url,
                        help="Your payment processor's page, printed on invoices. Can include {number} and {amount}."),
    "LAW_FIRM_ID": dict(section="branding", label="Law firm ID (LEDES)", default="", check=_plain(40),
                        help="Your firm's ID in clients' e-billing systems, used in LEDES files."),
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
