"""Applicant accounts the agent creates in the candidate's name.

Workday alone gates dozens of roles behind per-employer signups, so an apply
worker may create the account. The rules live in docs/playbooks/accounts.md;
this module is the mechanics, so no agent ever invents a password scheme or a
ledger format of its own. The account email is the profile's
`identity.email` (profile/answers.yml), never a guess.

Passwords go in the macOS login Keychain, one per account, and nowhere else
(service `jobbot.<tenant>.<portal>`, account = that email). The ledger at
out/documents/accounts.jsonl lists what exists and never holds a secret.

    .venv/bin/python -m jobbot.accounts lookup   <apply_url>
    .venv/bin/python -m jobbot.accounts new      <apply_url>
    .venv/bin/python -m jobbot.accounts password <apply_url>
    .venv/bin/python -m jobbot.accounts record   <apply_url> <job_id>
    .venv/bin/python -m jobbot.accounts list

`password` is the only command that prints a secret, and it exists because
the agent has to type the value into the signup form.
"""
from __future__ import annotations

import json
import secrets
import string
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from . import portals

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "out" / "documents" / "accounts.jsonl"
#: Keychain service prefix: `jobbot.<tenant>.<portal>`.
SERVICE_PREFIX = "jobbot"

_SPECIALS = "!@#$%^*-_+="


def account_email() -> str:
    """`identity.email` from the profile (profile/answers.yml). Never a guess."""
    from . import profile

    try:
        email = str(profile.identity().get("email") or "").strip()
    except profile.ProfileError as e:
        raise SystemExit(f"{e} -- park, do not guess an email")
    if not email:
        raise SystemExit("answers.yml has no identity.email -- park, do not guess one")
    return email


def service_name(url: str) -> str:
    """Keychain service string, e.g. `jobbot.nvidia.workday`."""
    portal, tenant = portals.portal_of(url), portals.tenant_of(url)
    if not tenant:
        raise SystemExit(f"no account tenant for {url!r} (portal={portal})")
    return f"{SERVICE_PREFIX}.{tenant}.{portal}"


def generate_password(length: int = 24) -> str:
    """Random, and satisfies every Workday tenant rule seen so far:
    upper, lower, digit and special all present."""
    alphabet = string.ascii_letters + string.digits + _SPECIALS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
            and any(c in _SPECIALS for c in pw)
        ):
            return pw


def _keychain_get(service: str) -> str | None:
    r = subprocess.run(
        ["security", "find-generic-password", "-s", service, "-w"],
        capture_output=True, text=True,
    )
    return r.stdout.rstrip("\n") if r.returncode == 0 else None


def _keychain_put(service: str, account: str, password: str) -> None:
    # No -U: an existing entry is never overwritten. Overwriting the password
    # of an account that really exists locks the candidate out of it.
    r = subprocess.run(
        ["security", "add-generic-password", "-a", account, "-s", service, "-w", password],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise SystemExit(f"Keychain write failed for {service}: {r.stderr.strip()}")


def ledger_rows() -> list[dict]:
    try:
        return [json.loads(l) for l in LEDGER.read_text(encoding="utf-8").splitlines() if l.strip()]
    except FileNotFoundError:
        return []


def find(url: str) -> dict | None:
    service = service_name(url)
    for row in ledger_rows():
        if row.get("keychain_service") == service:
            return row
    return None


def ensure_password(url: str) -> tuple[str, bool]:
    """Return (service, created). Reuses an existing Keychain entry.

    Reuse is deliberate: an entry with no ledger row means a previous signup
    stopped partway. If that account did get created, this is its password;
    if it did not, reusing it costs nothing.
    """
    service = service_name(url)
    if _keychain_get(service) is not None:
        return service, False
    _keychain_put(service, account_email(), generate_password())
    return service, True


def record(url: str, job_id: str, sso: str = "") -> dict:
    """Append to the ledger once the account verifiably exists. Idempotent.

    `sso` ("google", ...) records an account created through a single sign-on
    button, which has no password and so no Keychain entry (Microsoft's
    careers site works this way). Workers then sign in with that button,
    never by password.
    """
    existing = find(url)
    if existing:
        return existing
    service = service_name(url)
    if not sso and _keychain_get(service) is None:
        raise SystemExit(f"no Keychain entry {service} -- run `new` before `record`, "
                         f"or `record <url> <job_id> --sso google` for a sign-on account")
    parsed = urlparse(url.strip())
    row = {
        "portal": portals.portal_of(url),
        "tenant": portals.tenant_of(url),
        "url": f"{parsed.scheme}://{parsed.netloc}",
        "email": account_email(),
        "keychain_service": service,   # the account's id; holds no password when `sso` is set
        "sso": sso,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "job_id": job_id,
    }
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return row


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"lookup", "new", "password", "record", "list"}:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "list":
        for row in ledger_rows():
            print(f"{row.get('portal',''):10} {row.get('tenant',''):16} {row.get('keychain_service','')}")
        return 0
    if not args:
        print(f"usage: {cmd} <apply_url>", file=sys.stderr)
        return 2
    url = args[0]
    if cmd == "lookup":
        service = service_name(url)
        row = find(url)
        in_keychain = _keychain_get(service) is not None
        state = "exists" if row else ("partial" if in_keychain else "none")
        sso = f" sso={row['sso']}" if row and row.get("sso") else ""
        print(f"portal={portals.portal_of(url)} tenant={portals.tenant_of(url)} "
              f"service={service} account={state}{sso}")
        return 0
    if cmd == "new":
        service, created = ensure_password(url)
        print(f"{'created' if created else 'reused'} Keychain entry {service}")
        return 0
    if cmd == "password":
        pw = _keychain_get(service_name(url))
        if pw is None:
            print("no Keychain entry -- run `new` first", file=sys.stderr)
            return 1
        print(pw)
        return 0
    if cmd == "record":
        if len(args) < 2:
            print("usage: record <apply_url> <job_id>", file=sys.stderr)
            return 2
        sso = args[3] if len(args) >= 4 and args[2] == "--sso" else ""
        row = record(url, args[1], sso=sso)
        print(f"recorded {row['keychain_service']}" + (f" (sign in with {row['sso']}, no password)" if row.get("sso") else ""))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
