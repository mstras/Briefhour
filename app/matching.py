"""Map email addresses to a client/matter using address and @domain rules."""
import os
from . import config, db


def _own_addresses() -> set[str]:
    """Everyone at the firm: users' logins, their mailbox addresses and OWN_ADDRESSES never identify a client."""
    own = {os.environ.get("IMAP_USER", "").lower()}
    try:
        own |= {r["a"].lower() for r in db.query("SELECT email a FROM users UNION SELECT username FROM mailboxes "
                                                 "WHERE username IS NOT NULL") if r["a"]}
    except Exception:
        pass
    own |= {a.strip().lower() for a in config.get("OWN_ADDRESSES").replace(";", ",").split(",") if a.strip()}
    return {a for a in own if a}


def _firm_domains() -> set[str]:
    return {d.strip().lower().lstrip("@") for d in config.get("FIRM_DOMAINS").replace(";", ",").split(",") if d.strip()}


def counterparties(direction: str, from_addr: str, to_addrs: str, cc_addrs: str) -> list[str]:
    """Addresses that identify the client: the sender for inbound mail, recipients for outbound."""
    if direction == "in":
        candidates = [from_addr] + to_addrs.split(",") + cc_addrs.split(",")
    else:
        candidates = to_addrs.split(",") + cc_addrs.split(",")
    own, firm = _own_addresses(), _firm_domains()
    out = []
    for a in candidates:
        a = (a or "").strip().lower()
        if not a or a in own or a.split("@")[-1] in firm or a in out:
            continue
        out.append(a)
    return out


def match(addresses: list[str]) -> tuple[int | None, int | None]:
    rules = {r["pattern"]: r for r in db.query("SELECT * FROM match_rules")}
    # exact address beats domain; earlier addresses beat later ones
    for a in addresses:
        if a in rules:
            return rules[a]["client_id"], rules[a]["matter_id"]
    for a in addresses:
        dom = "@" + a.split("@")[-1]
        if dom in rules:
            return rules[dom]["client_id"], rules[dom]["matter_id"]
    return None, None


def rematch_unassigned() -> int:
    """Run after rules change: tag any still-unassigned emails."""
    n = 0
    for e in db.query("SELECT * FROM emails WHERE client_id IS NULL AND status='new'"):
        cid, mid = match(counterparties(e["direction"], e["from_addr"] or "", e["to_addrs"] or "", e["cc_addrs"] or ""))
        if cid:
            db.execute("UPDATE emails SET client_id=?, matter_id=? WHERE id=?", (cid, mid, e["id"]))
            n += 1
    return n
