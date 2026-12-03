"""Pure helpers for gohub: formatting, version sorting, README/licence extraction from cached module zips."""
import logging
import re
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

VER_PRE_RE = re.compile(r"^v\d+\.\d+\.\d+-")
MODNAME_RE = re.compile(r"^[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*$")


# ---------- formatting ----------
def human_size(n):
    n = int(n or 0)
    if n < 1000:
        return f"{n} B"
    v = float(n)
    for unit in ("kB", "MB", "GB", "TB"):
        v /= 1000.0
        if v < 999.95 or unit == "TB":
            return f"{v:.1f} {unit}"


def compact_number(value):
    n = int(value or 0)
    if abs(n) < 1000:
        return str(n)
    v = float(n)
    for unit in ("k", "M", "B", "T"):
        v /= 1000.0
        if abs(v) < 999.95 or unit == "T":
            return f"{v:.1f}".rstrip("0").rstrip(".") + unit
    return str(n)


def to_utc(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        p = parse_iso(value)
        if p:
            return p
    return datetime.fromtimestamp(float(value or 0), tz=timezone.utc)


def parse_iso(value):
    if not value:
        return None
    try:
        p = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return p if p.tzinfo else p.replace(tzinfo=timezone.utc)


def time_ago(ts, now=None):
    s = max(0, int((time.time() if now is None else now) - ts))
    if s < 60:
        return "just now"
    for limit, unit, size in ((3600, "minute", 60), (86400, "hour", 3600),
                              (30 * 86400, "day", 86400), (365 * 86400, "month", 30 * 86400)):
        if s < limit:
            n = s // size
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    n = s // (365 * 86400)
    return f"{n} year{'' if n == 1 else 's'} ago"


def iso_date(value):
    p = parse_iso(value)
    return f"{p:%b} {p.day}, {p.year}" if p else ""


def page_numbers(page, pages, around=2):
    wanted = sorted({1, pages} | {n for n in range(page - around, page + around + 1) if 1 <= n <= pages})
    out = []
    for n in wanted:
        if out:
            gap = n - out[-1]
            if gap == 2:
                out.append(n - 1)
            elif gap > 2:
                out.append(None)
        out.append(n)
    return out


def sparkline(daily, width=180, height=40, pad=2):
    """SVG polyline points for [[iso_day, count], ...]; empty when there are fewer than two days."""
    pts = []
    for item in daily:
        try:
            pts.append((date.fromisoformat(item[0]).toordinal(), int(item[1])))
        except (TypeError, ValueError, IndexError):
            continue
    if len(pts) < 2:
        return ""
    first, last = pts[0][0], pts[-1][0]
    span, peak = max(1, last - first), max(c for _, c in pts)
    uw, uh = width - 2 * pad, height - 2 * pad
    return " ".join(f"{pad + uw * (o - first) / span:.1f},{height - pad - (uh * c / peak if peak else 0):.1f}"
                    for o, c in pts)


@dataclass
class Listing:
    items: list = field(default_factory=list)
    total: int = 0
    page: int = 1
    per_page: int = 30

    @property
    def pages(self): return max(1, -(-self.total // self.per_page))
    @property
    def first(self): return 0 if self.total == 0 else (self.page - 1) * self.per_page + 1
    @property
    def last(self): return min(self.total, self.page * self.per_page)


# ---------- versions ----------
def vkey(v):
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)(?:-([^+]*))?", v)
    if not m:
        return (0, 0, 0, 0, v)
    a, b, c, pre = m.groups()
    return (int(a), int(b), int(c), 0 if pre else 1, pre or "")


def is_pre(v):
    return bool(VER_PRE_RE.match(v))


def latest_of(versions):
    vs = [v for v in versions if v]
    stable = [v for v in vs if not is_pre(v)]
    pool = stable or vs
    return max(pool, key=vkey) if pool else None


def valid_module_name(q):
    return bool(MODNAME_RE.fullmatch(q)) and "." in q.split("/")[0] and ".." not in q


def repo_url(name):
    m = re.match(r"^(github\.com|gitlab\.com|bitbucket\.org)/([^/]+)/([^/]+)", name)
    return f"https://{m[1]}/{m[2]}/{m[3]}" if m else ""


# ---------- licence / README from the cached zip ----------
_LICENSES = (
    ("Apache-2.0", ("apache license", "version 2.0")),
    ("MPL-2.0", ("mozilla public license",)),
    ("LGPL", ("gnu lesser general public license",)),
    ("AGPL-3.0", ("gnu affero general public license",)),
    ("GPL-3.0", ("gnu general public license", "version 3")),
    ("GPL-2.0", ("gnu general public license", "version 2")),
    ("Unlicense", ("this is free and unencumbered software",)),
    ("ISC", ("permission to use, copy, modify, and/or distribute",)),
    ("BSD-3-Clause", ("redistribution and use in source and binary forms", "neither the name")),
    ("BSD-2-Clause", ("redistribution and use in source and binary forms",)),
    ("MIT", ("permission is hereby granted, free of charge",)),
)


def license_name(text):
    low = " ".join(text.lower().split())
    for name, needles in _LICENSES:
        if all(n in low for n in needles):
            return name
    return "See LICENSE file" if text.strip() else ""


_README_RE = re.compile(r"readme(\.(md|markdown|rst|txt))?", re.I)
_LICENSE_RE = re.compile(r"(license|licence|copying|unlicense)(\.(md|txt))?", re.I)


def zip_meta(path, name, version, max_text=500_000):
    out = dict(readme="", readme_name="", license="", files=0, unpacked=0, packages=[])
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        return out
    prefix, pkgs, readmes, licences = f"{name}@{version}/", set(), [], []
    with zf:
        for info in zf.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            rel = info.filename[len(prefix):]
            out["files"] += 1
            out["unpacked"] += info.file_size
            if "/" not in rel:
                if _README_RE.fullmatch(rel):
                    readmes.append((rel, info))
                elif _LICENSE_RE.fullmatch(rel):
                    licences.append(info)
            if rel.endswith(".go") and not rel.endswith("_test.go") and "/testdata/" not in "/" + rel \
                    and "/internal/" not in "/" + rel:
                pkgs.add(rel.rpartition("/")[0])
        readmes.sort(key=lambda t: (not t[0].lower().endswith((".md", ".markdown")), t[0]))
        if readmes:
            out["readme_name"] = readmes[0][0]
            out["readme"] = zf.open(readmes[0][1]).read(max_text).decode("utf-8", "replace")
        if licences:
            out["license"] = license_name(zf.open(licences[0]).read(20000).decode("utf-8", "replace"))
    out["packages"] = sorted(pkgs)[:300]
    return out


def repo_bases(name, version):
    """(link base, image base) used to resolve a README's relative links, for GitHub-hosted modules."""
    m = re.match(r"^github\.com/([^/]+)/([^/]+)(?:/v\d+)?$", name)
    if not m:
        return None, None
    ref = version.split("+")[0]
    pseudo = re.search(r"-\d{14}-([0-9a-f]{12})$", ref)
    ref = pseudo.group(1) if pseudo else ref
    root = f"{m.group(1)}/{m.group(2)}/{ref}/"
    return f"https://github.com/{m.group(1)}/{m.group(2)}/blob/{ref}/", f"https://raw.githubusercontent.com/{root}"


def render_readme(raw, filename, blob_base=None, raw_base=None):
    """Safe HTML for a README, or None to show it as plain text.

    Markdown uses the built-in mdlite renderer (no dependencies). reStructuredText uses readme_renderer when it is
    installed. Anything else (README, README.txt) is plain text, as on GitHub.
    """
    if not raw or not raw.strip():
        return None
    low = filename.lower()
    try:
        if low.endswith((".md", ".markdown")):
            import mdlite
            return mdlite.render(raw, blob_base, raw_base)
        if low.endswith(".rst"):
            from readme_renderer import rst
            return rst.render(raw)
    except ImportError:
        return None
    except Exception:
        logging.getLogger("gohub").exception("README rendering failed for %s", filename)
    return None
