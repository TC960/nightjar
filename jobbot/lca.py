"""Aggregate a DOL OFLC LCA disclosure file into per-employer tech-hiring counts.

Why
---
`h1b.py` answers "has this company ever had H-1B petitions approved" from
USCIS data that stops at FY2023 and has no occupation. The DOL LCA
disclosure file is the upstream record: every Labor Condition Application an
employer files before an H-1B petition, with the SOC occupation code, the
prevailing-wage level and whether the worker is placed at a third-party
client. Filtered to software / data / ML occupations it is the best public
answer to "who actually sponsors early-career people in these roles, now", and the employer
list doubles as a company universe for board discovery (`company_universe`).

Getting the file
----------------
https://www.dol.gov/agencies/eta/foreign-labor/performance → "LCA Programs"
→ LCA_Disclosure_Data_FY<year>_Q<n>.xlsx. dol.gov sits behind Akamai and
answers 403 to scripted clients (checked 2026-09-27 with a browser UA), so
the file is downloaded through a real browser and passed in by path. The
current fiscal year's file is cumulative (FY2026_Q3 = Oct 2025 – Jun 2026,
~1.03M rows, 250 MB zipped, 1.6 GB of sheet XML).

Parsing
-------
openpyxl would need several GB of RAM and ~30 minutes for that sheet. The
xlsx is streamed instead: shared strings are loaded once, then the sheet XML
is read in chunks and each <row> is decoded with a regex, keeping only the
dozen columns used here. ~4 minutes on a laptop, flat memory.

Counting
--------
Only H-1B rows whose CASE_STATUS starts with "Certified" (which includes
"Certified - Withdrawn": the employer still got the LCA) and whose SOC code
is a tech occupation (`TECH_SOC_PREFIXES`). One row = one LCA; the
TOTAL_WORKER_POSITIONS sum is kept separately because staffing firms file
one LCA for many workers.

Per employer:
  lca_tech         certified tech LCAs
  lca_tech_level12 of those, prevailing-wage level I or II (entry / early
                   career — the new-grad signal)
  third_party_share share of tech LCAs where the worker sits at a secondary
                   entity (client site). High = IT staffing / outsourcing.
  h1b_dependent    the employer declared itself H-1B dependent on most of
                   them (>15% of its workforce on H-1B: staffing firms)
  domain           most common EMPLOYER_POC_EMAIL domain, once free-mail and
                   law-firm domains (a domain shared by many unrelated
                   employers) are removed
"""
from __future__ import annotations

import html
import re
import sys
import zipfile
from collections import Counter, defaultdict
from xml.etree.ElementTree import iterparse

#: 2018 SOC. 15-12xx is every computer occupation (software devs 15-1252,
#: QA 15-1253, web 15-1254/5, data/db 15-1242/3, security 15-1212, research
#: scientists 15-1221, analysts 15-1211, other 15-1299); 15-11xx is the 2010
#: SOC spelling still used on a few filings. 15-2051 data scientists,
#: 15-2041 statisticians, 15-2031 operations research (quant roles).
TECH_SOC_PREFIXES = ("15-11", "15-12", "15-2051", "15-2041", "15-2031")

FIELDS = (
    "CASE_STATUS", "VISA_CLASS", "JOB_TITLE", "SOC_CODE", "TOTAL_WORKER_POSITIONS",
    "EMPLOYER_NAME", "TRADE_NAME_DBA", "EMPLOYER_CITY", "EMPLOYER_STATE", "NAICS_CODE",
    "EMPLOYER_POC_EMAIL", "SECONDARY_ENTITY", "PW_WAGE_LEVEL", "WORKSITE_STATE", "H_1B_DEPENDENT",
)

FREE_MAIL = frozenset({
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com",
    "live.com", "msn.com", "protonmail.com", "proton.me", "ymail.com", "rediffmail.com",
    "comcast.net", "me.com", "mail.com", "googlemail.com", "yahoo.co.in", "qq.com", "163.com",
})

#: A POC-email domain used by this many distinct employers is a law firm or
#: an HR/immigration vendor, not the employer's own domain.
SHARED_DOMAIN_EMPLOYERS = 4

_ROW = re.compile(r"<row\b[^>]*>(.*?)</row>", re.S)
_CELL = re.compile(r'<c r="([A-Z]+)\d+"([^>]*?)(?:/>|>(.*?)</c>)', re.S)
_V = re.compile(r"<v>(.*?)</v>", re.S)
_T = re.compile(r"<t[^>]*>(.*?)</t>", re.S)


def is_tech_soc(code: str) -> bool:
    return (code or "").strip().startswith(TECH_SOC_PREFIXES)


def _shared_strings(zf: zipfile.ZipFile) -> list[str]:
    out: list[str] = []
    try:
        fh = zf.open("xl/sharedStrings.xml")
    except KeyError:
        return out
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    for _ev, el in iterparse(fh, events=("end",)):
        if el.tag == ns + "si":
            out.append("".join(t.text or "" for t in el.iter(ns + "t")))
            el.clear()
    return out


def _sheet_name(zf: zipfile.ZipFile) -> str:
    names = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
    return sorted(names)[0]


def iter_rows(path: str, fields=FIELDS, chunk: int = 8 << 20):
    """Yield {field: value} for every data row of the first sheet. Streams."""
    zf = zipfile.ZipFile(path)
    sst = _shared_strings(zf)
    fh = zf.open(_sheet_name(zf))
    cols: dict[str, str] | None = None  # column letter -> field
    tail = ""
    while True:
        block = fh.read(chunk)
        if not block and not tail:
            break
        text = tail + block.decode("utf-8", "replace")
        cut = text.rfind("</row>")
        if block and cut < 0:
            tail = text
            continue
        body, tail = (text[: cut + 6], text[cut + 6:]) if block else (text, "")
        for m in _ROW.finditer(body):
            vals: dict[str, str] = {}
            for col, attrs, inner in _CELL.findall(m.group(1)):
                if cols is not None and col not in cols:
                    continue
                inner = inner or ""
                if 't="s"' in attrs:
                    v = _V.search(inner)
                    try:
                        val = sst[int(v.group(1))] if v else ""
                    except (ValueError, IndexError):
                        val = ""
                elif 't="inlineStr"' in attrs:
                    val = html.unescape("".join(_T.findall(inner)))
                else:
                    v = _V.search(inner)
                    val = html.unescape(v.group(1)) if v else ""
                vals[col] = val
            if cols is None:
                cols = {c: v.strip().upper() for c, v in vals.items() if v.strip().upper() in fields}
                continue
            yield {cols[c]: v for c, v in vals.items() if c in cols}
        if not block:
            break


def _email_domain(email: str) -> str:
    e = (email or "").strip().lower()
    if "@" not in e:
        return ""
    dom = e.rsplit("@", 1)[1].strip(" .>")
    parts = dom.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else dom


def aggregate(rows, *, norm) -> dict[str, dict]:
    """Per normalised employer: counts over certified H-1B tech LCAs."""
    agg: dict[str, dict] = {}
    names: dict[str, Counter] = defaultdict(Counter)
    domains: dict[str, Counter] = defaultdict(Counter)
    titles: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if (r.get("VISA_CLASS") or "").strip().upper() != "H-1B":
            continue
        if not (r.get("CASE_STATUS") or "").strip().lower().startswith("certified"):
            continue
        if not is_tech_soc(r.get("SOC_CODE", "")):
            continue
        raw = (r.get("EMPLOYER_NAME") or "").strip()
        key = norm(raw)
        if not key:
            continue
        e = agg.setdefault(key, {"lca_tech": 0, "lca_tech_level12": 0, "positions": 0,
                                 "third_party": 0, "dependent": 0, "state": "", "naics": ""})
        e["lca_tech"] += 1
        if (r.get("PW_WAGE_LEVEL") or "").strip().upper() in ("I", "II"):
            e["lca_tech_level12"] += 1
        try:
            e["positions"] += int(float(r.get("TOTAL_WORKER_POSITIONS") or 1))
        except ValueError:
            e["positions"] += 1
        if (r.get("SECONDARY_ENTITY") or "").strip().lower() in ("yes", "y"):
            e["third_party"] += 1
        if (r.get("H_1B_DEPENDENT") or "").strip().lower() in ("yes", "y"):
            e["dependent"] += 1
        if not e["state"]:
            e["state"] = (r.get("EMPLOYER_STATE") or "").strip()
            e["naics"] = (r.get("NAICS_CODE") or "").strip()
        names[key][raw] += 1
        d = _email_domain(r.get("EMPLOYER_POC_EMAIL", ""))
        if d:
            domains[key][d] += 1
        t = (r.get("JOB_TITLE") or "").strip().title()
        if t:
            titles[key][t] += 1

    # Domains shared across many employers belong to law firms / vendors.
    users: Counter = Counter()
    for key, c in domains.items():
        for d in c:
            users[d] += 1
    for key, e in agg.items():
        e["name"] = names[key].most_common(1)[0][0]
        e["third_party_share"] = round(e.pop("third_party") / e["lca_tech"], 3)
        e["h1b_dependent"] = e.pop("dependent") * 2 > e["lca_tech"]
        own = [(d, n) for d, n in domains[key].most_common()
               if d not in FREE_MAIL and users[d] < SHARED_DOMAIN_EMPLOYERS]
        e["domain"] = own[0][0] if own else ""
        e["top_titles"] = [t for t, _n in titles[key].most_common(3)]
    return agg


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - manual tool
    import argparse
    import json

    from .h1b import _norm

    ap = argparse.ArgumentParser(prog="jobbot.lca")
    ap.add_argument("xlsx")
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="", help="e.g. FY2026Q3")
    args = ap.parse_args(argv)
    n = 0

    def counted():
        nonlocal n
        for r in iter_rows(args.xlsx):
            n += 1
            if n % 100000 == 0:
                print(f"[lca] {n} rows", file=sys.stderr)
            yield r

    agg = aggregate(counted(), norm=_norm)
    out = {"_meta": {"source": "DOL OFLC LCA disclosure", "file": args.xlsx.rsplit("/", 1)[-1],
                     "label": args.label, "rows": n, "tech_soc_prefixes": list(TECH_SOC_PREFIXES),
                     "employers": len(agg)},
           "employers": agg}
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(f"[lca] {n} rows -> {len(agg)} employers with certified tech H-1B LCAs", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
