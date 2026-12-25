"""Which applicant portal a URL belongs to.

One place to answer "what board is this job on", because three things need
the same answer: discovery (which portals we can apply through at all), the
queue (each row carries its `portal` so the applying agent knows which
playbook to read and which browser tab to work in), and account creation
(a Workday account belongs to one tenant, not to Workday as a whole).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlparse

#: host substring -> portal name. Order matters only if hosts overlap; they
#: do not today.
_HOSTS = (
    ("greenhouse.io", "greenhouse"),
    ("ashbyhq.com", "ashby"),
    ("lever.co", "lever"),
    ("myworkdayjobs.com", "workday"),
    ("myworkdaysite.com", "workday"),
    ("workatastartup.com", "waas"),
    # Discovered (2026-09-27) but NOT applyable: no playbook, no worker.
    ("smartrecruiters.com", "smartrecruiters"),
    ("workable.com", "workable"),
)

#: Portals an applying agent has a playbook for. Workday joined 2026-09-22,
#: once the agent could create the per-tenant accounts itself
#: (docs/playbooks/accounts.md). Before that, 893 Workday rows in the Simplify
#: index were discarded before ranking ever saw them.
#:
#: `waas` (Work at a Startup) joined 2026-10-03. Registration matters here
#: because an unregistered host is dropped silently as non-applyable, which
#: would discard every row the source produces.
#:
#: This comment used to say the site was login-gated and so carried no
#: `fetch_jobs()`. That was wrong and is corrected here rather than left to
#: read confidently: plain `curl` gets HTTP 406 from the board, which looks
#: like a wall but is only header rejection. With browser headers the listing
#: and every posting return 200, server-rendered, with the whole view as JSON
#: in an Inertia `data-page` attribute. `jobbot/waas_source.py` therefore has
#: a real `fetch_jobs()` and needs no account and no browser; only *applying*
#: needs the YC login. See `docs/playbooks/workatastartup.md`.
APPLYABLE = ("greenhouse", "ashby", "lever", "workday", "waas")


def _load_big_names() -> tuple[tuple[str, str, str], ...]:
    """(host, path prefix or "", portal) for the curated big employers in
    jobbot/big_names.json. "jobs.smartrecruiters.com/LinkedIn3" is a host
    plus a path prefix."""
    import json
    from pathlib import Path

    try:
        rows = json.loads((Path(__file__).resolve().parent / "big_names.json")
                          .read_text(encoding="utf-8"))["companies"]
    except (OSError, ValueError, KeyError):
        return ()
    out = []
    for r in rows:
        for h in r.get("hosts", []) if r.get("portal") else []:
            host, _, path = h.lower().partition("/")
            out.append((host, "/" + path if path else "", r["portal"]))
    return tuple(out)


def _load_auto_apply() -> dict[str, dict]:
    """portal -> its big_names.json entry, for big names with `auto_apply`:
    a mapped playbook and a nightly worker."""
    import json
    from pathlib import Path

    try:
        rows = json.loads((Path(__file__).resolve().parent / "big_names.json")
                          .read_text(encoding="utf-8"))["companies"]
    except (OSError, ValueError, KeyError):
        return {}
    return {r["portal"]: r for r in rows if r.get("portal") and r.get("auto_apply")}


#: Big employers on their own careers sites (jobbot/big_names.json).
#: Discovery keeps their jobs. Those with `auto_apply` have a playbook and a
#: worker and are APPLYABLE; the rest are MANUAL: ranked and shown to the
#: candidate in the Big names deck.
_BIG_HOSTS = _load_big_names()
AUTO_APPLY = _load_auto_apply()
APPLYABLE = APPLYABLE + tuple(p for p in AUTO_APPLY if p not in APPLYABLE)
MANUAL = tuple(n for n in dict.fromkeys(name for _, _, name in _BIG_HOSTS) if n not in APPLYABLE)


def _host_matches(host: str, needle: str) -> bool:
    return host == needle or host.endswith("." + needle)


def portal_of(url: str) -> str:
    """'greenhouse' | 'ashby' | 'lever' | 'workday' | 'waas' | a big name
    from big_names.json | 'smartrecruiters' | 'workable' | 'other'.

    Big names with a path prefix are checked first: LinkedIn lives on
    SmartRecruiters under /LinkedIn3/, and the plain smartrecruiters entry
    would otherwise claim it (and a host-only entry would admit every
    SmartRecruiters job)."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    for needle, prefix, name in _BIG_HOSTS:
        if prefix and _host_matches(host, needle) and (path == prefix or path.startswith(prefix + "/")):
            return name
    for needle, name in _HOSTS:
        if _host_matches(host, needle):
            return name
    for needle, prefix, name in _BIG_HOSTS:
        if not prefix and _host_matches(host, needle):
            return name
    return "other"


def is_applyable(url: str) -> bool:
    return portal_of(url) in APPLYABLE


def is_manual(url: str) -> bool:
    """A curated big employer's own site: the candidate applies there themselves."""
    return portal_of(url) in MANUAL


def _gh_jid(url: str) -> bool:
    jid = (parse_qs(urlparse(url or "").query).get("gh_jid") or [""])[0]
    return bool(re.fullmatch(r"\d{5,}", jid))


def is_admitted(url: str) -> bool:
    """Whether discovery keeps a job: an applyable portal, a curated big
    employer (shown to the candidate to apply themselves), or a Greenhouse job on the
    company's own domain (`?gh_jid=`), which apply rewrites to the public
    Greenhouse form (jobbot/gh_custom.py). Those used to be dropped here,
    before gh_custom ever saw them."""
    return is_applyable(url) or is_manual(url) or _gh_jid(url)


def tenant_of(url: str) -> str:
    """The account boundary within a portal.

    Workday accounts are per employer: `nvidia.wd5.myworkdayjobs.com` and
    `micron.wd1.myworkdayjobs.com` share nothing. The tenant is the first host
    label, or the path segment after `/recruiting/` on the myworkdaysite shape.
    Returns '' for portals where the agent never holds an account.

    A big name on its own careers site (big_names.json) is one account for the
    whole company, so its tenant is its portal name: `jobbot.amazon.amazon`.
    Added 2026-11-05 when the Amazon and TikTok mapping agents could not store
    a password ("no account tenant ... (portal=amazon)").
    """
    portal = portal_of(url)
    if portal in {name for _, _, name in _BIG_HOSTS}:
        return portal
    if portal != "workday":
        return ""
    p = urlparse(url.strip())
    host = (p.hostname or "").lower()
    if host.endswith("myworkdaysite.com"):
        parts = [x for x in (p.path or "").split("/") if x]
        if "recruiting" in parts:
            i = parts.index("recruiting")
            if i + 1 < len(parts):
                return parts[i + 1].lower()
        return ""
    return host.split(".")[0]


def board_slug(url: str) -> str:
    """The employer's own handle on its portal: the Workday tenant, or the
    Greenhouse / Ashby / Lever board slug. '' when the URL carries none.

    Added 2026-10-09 for joining employer emails to applications: the ledger
    names a company however the source did ("Initrode", "Globexlabs"), the
    email however the employer signs ("Initech", "Globex"), and the board
    (`globex`, `globexlabs`) is the one name both trace back to.
    """
    raw = (url or "").strip()
    portal = portal_of(raw)
    if portal == "workday":
        return tenant_of(raw)
    if portal not in ("greenhouse", "ashby", "lever"):
        return ""
    p = urlparse(raw)
    embed = parse_qs(p.query).get("for")
    if portal == "greenhouse" and embed:
        return embed[0].strip().lower()
    parts = [unquote(x).strip().lower() for x in (p.path or "").split("/") if x.strip()]
    if portal == "greenhouse" and (p.hostname or "").startswith("my.") and parts[:1] == ["jobs"]:
        parts = parts[1:]
    if not parts or parts[0] in ("embed", "jobs"):
        return ""
    return parts[0]


_GH_ID = re.compile(r"/jobs/(\d+)")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
#: Workday's repost counter: `_482201-1`, `_JR100001-3`, `_R-100002-1`. Only
#: a 1-2 digit tail after a run of 4+ digits, because many requisition ids
#: carry a hyphenated number of their own (`REQ-2026-0001`, `R26-0002`,
#: `202601-000003`) and stripping that would merge different jobs.
_WD_REPOST = re.compile(r"(\d{4,})-\d{1,2}$")


def workday_req(slug: str) -> str:
    """The requisition id at the end of a Workday job slug, repost suffix
    removed: `software-engineer---summer-intern-2027_482201-2` -> `482201`.

    A tenant posts one requisition on several career sites (Initrode's interns
    are on both `initrode_careers` and `Globex_Careers` of tenant `gbx`), under
    different titles' slugs and `-<n>` counters. The id after the last `_` is
    what they share. '' when the slug has no `_<id>` tail.
    """
    slug = (slug or "").strip().lower()
    if "_" not in slug:
        return ""
    req = slug.rsplit("_", 1)[1]
    if not any(c.isdigit() for c in req):
        return ""
    return _WD_REPOST.sub(r"\1", req)


def job_key(url: str) -> str:
    """One identity per opening, whichever source or URL variant it came from.

    Added 2026-09-23 with the speedyapply / zshah sources. The generic apply-URL
    key treated these as different jobs, and so did not deduplicate them:
      nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/.../X_JR2025900
      nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/.../X_JR2025900
      boards.greenhouse.io/acme/jobs/4000000001?gh_jid=4000000001
      job-boards.greenhouse.io/acme/jobs/4000000001
      jobs.ashbyhq.com/initech/<uuid>/application  vs  .../<uuid>
    Each of those would have been a second application to the same opening.
    Returns '' when no portal-native id is found; callers fall back to other keys.
    """
    raw = (url or "").strip()
    portal = portal_of(raw)
    if portal == "other":
        return ""
    p = urlparse(raw)
    path = (p.path or "").lower().rstrip("/")
    query = (p.query or "").lower()
    if portal == "greenhouse":
        m = re.search(r"gh_jid=(\d+)", query) or _GH_ID.search(path)
        return f"gh:{m.group(1)}" if m else ""
    if portal in ("ashby", "lever"):
        m = _UUID.search(path)
        if m:
            return f"{portal}:{m.group(0)}"
        parts = [x for x in path.split("/") if x and x not in ("apply", "application")]
        return f"{portal}:{'/'.join(parts[-2:])}" if len(parts) >= 2 else ""
    if portal == "workday":
        # Keyed on (tenant, requisition id), not the slug: a subsidiary's two
        # internships were applied to on
        # gbx/initrode_careers (`..._482201-1`) and came back queued from
        # gbx/Globex_Careers (`..._482201-2`) as "Globex". Site, title slug
        # and repost counter all differ; tenant and requisition do not.
        parts = [x for x in path.split("/") if x and x != "apply"]
        if "job" in parts and parts[-1] != "job":
            return f"wd:{tenant_of(raw)}:{workday_req(parts[-1]) or parts[-1]}"
        return ""
    return ""
