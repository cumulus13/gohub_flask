"""gohub_flask - caching Go module proxy (GOPROXY protocol) with SQLite/PostgreSQL, Redis and a web UI."""
import hmac
import ipaddress
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import requests
from flask import Flask, Response, abort, g, jsonify, make_response, render_template, request, send_file, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from helpers import (
    Listing,
    compact_number,
    human_size,
    is_pre,
    iso_date,
    latest_of,
    page_numbers,
    parse_iso,
    render_readme,
    repo_bases,
    repo_url,
    sparkline,
    time_ago,
    to_utc,
    valid_module_name,
    vkey,
    zip_meta,
)

try:  # optional: load .env files when envdot is installed
    from envdot import load_env
    load_env()
except ImportError:
    pass

VERSION = "1.1.0"
REPO_URL = "https://github.com/cumulus13/gohub_flask"


def env_list(name, default):
    v = os.getenv(name, default)
    if isinstance(v, (list, tuple)):
        v = ",".join(map(str, v))
    return [u.strip().rstrip("/") for u in str(v).split(",") if u.strip()]


def env(name, default=""):
    """Always text, even if envdot returns a typed value (int, bool, list) for it."""
    v = os.getenv(name, default)
    return default if v is None else str(v)


def env_bool(name, default=False):
    return env(name, "1" if default else "0").strip().lower() not in ("", "0", "false", "no", "off")


FAVICON_PATH = Path(env("FAVICON_PATH", "./templates/favicon/logo_500_16.ico"))
CACHE_DIR = Path(env("CACHE_DIR", "./data/cache"))
DB_PATH = Path(env("DB_PATH", "./data/gohub.db"))
DATABASE_URL = env("DATABASE_URL").strip()  # postgresql://user:pass@host/db ; empty = SQLite at DB_PATH
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
REDIS_URL = env("REDIS_URL").strip()  # redis://host:6379/0 ; empty = Redis disabled
REDIS_TTL = int(env("REDIS_TTL", "86400"))  # TTL of immutable small objects in Redis
REDIS_MAX_OBJECT = int(env("REDIS_MAX_OBJECT", "1048576"))  # bytes; .zip files are never put in Redis
API_CACHE_TTL = int(env("API_CACHE_TTL", "5"))
FLUSH_INTERVAL = int(env("FLUSH_INTERVAL", "30"))
UPSTREAMS = env_list("UPSTREAMS", "https://proxy.golang.org,https://goproxy.io")
SUMDB = env("SUMDB_UPSTREAM", "https://sum.golang.org").rstrip("/")
MUTABLE_TTL = int(env("MUTABLE_TTL", "300"))  # seconds for @v/list, @latest and branch/commit queries
ADMIN_TOKEN = env("ADMIN_TOKEN")
UI_PER_PAGE = min(100, max(10, int(env("UI_PER_PAGE", "30"))))
TRUST_PROXY = env_bool("TRUST_PROXY")
TIMEOUT = (10, 120)

# ---- who may use the proxy paths (@v/..., @latest, /sumdb/...) -------------------------------------------
# The go command REFUSES to send a username/password over plain http ("refusing to pass credentials to insecure
# URL"), so for an http server use one of these instead of credentials in GOPROXY:
#   ALLOWED_NETS  comma-separated CIDRs allowed to use the proxy; "private" = 10/8, 172.16/12, 192.168/16, loopback.
#                 Docker builds arrive from the Docker bridge network (usually 172.16.0.0/12), not from the LAN!
#   PROXY_TOKENS  comma-separated secrets; clients use GOPROXY=http://host:port/t/<token>,direct
# Access is granted when ANY configured mechanism matches. With none configured the proxy paths are open.
# AUTH_USERS="user:pass;user2:pass2" always protects the web UI and /api; with AUTH_SCOPE=all it is also accepted
# on the proxy paths (clients then need https).
AUTH_USERS = dict(p.split(":", 1) for p in env("AUTH_USERS").split(";") if ":" in p)
AUTH_SCOPE = env("AUTH_SCOPE", "ui").strip().lower()
PRIVATE_NETS = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7,fe80::/10"


def parse_nets(value):
    nets = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        for cidr in (PRIVATE_NETS.split(",") if part.lower() == "private" else [part]):
            try:
                nets.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError:
                raise ValueError(f"ALLOWED_NETS: {cidr!r} is not a valid address or CIDR network") from None
    return nets


ALLOWED_NETS = parse_nets(env("ALLOWED_NETS"))
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]{8,128}$")
_tokens = [t.strip() for t in env("PROXY_TOKENS").split(",") if t.strip()]
PROXY_TOKENS = [t for t in _tokens if TOKEN_RE.fullmatch(t)]

MOD_RE = re.compile(r"^[A-Za-z0-9._~!/-]+$")
VER_RE = re.compile(r"^v[0-9A-Za-z.+!_-]+$")
REV_RE = re.compile(r"^[A-Za-z0-9._+!~-]+$")
SUM_RE = re.compile(r"^\s*(?:require\s+)?(\S+)\s+(v\d[^\s/]*?)(?:/go\.mod)?(?:\s+h1:\S+)?(?:\s*//.*)?\s*$")
MIME = {"info": "application/json", "mod": "text/plain; charset=utf-8",
        "zip": "application/zip", "list": "text/plain; charset=utf-8",
        "latest": "application/json", "sumdb": "text/plain; charset=utf-8"}
SMALL = {"info", "mod", "list", "latest"}  # kinds eligible for Redis
SORTS = {"name": "module", "updated": "updated", "versions": "versions", "size": "size"}
PLACEHOLDER = "github.com/org/module"
FILES_PER_PAGE = 50

_CSP = "; ".join(("default-src 'none'", "script-src 'self'", "connect-src 'self'", "style-src 'self'",
                  "img-src 'self' data:", "font-src 'self'", "base-uri 'none'", "form-action 'self'",
                  "frame-ancestors 'none'"))

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 31536000  # static assets carry ?v=VERSION
if TRUST_PROXY:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


class TokenPrefix:
    """Accept /t/<token>/<normal path>: strip the prefix and flag the request as authorised.

    Credentials in the GOPROXY URL are refused by the go command over http, but a path prefix is not.
    """
    def __init__(self, wsgi):
        self.wsgi = wsgi

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if PROXY_TOKENS and path.startswith("/t/"):
            token, _, rest = path[3:].partition("/")
            if rest and any(hmac.compare_digest(token.encode(), t.encode()) for t in PROXY_TOKENS):
                environ["PATH_INFO"] = "/" + rest
                environ["gohub.token_ok"] = True
        return self.wsgi(environ, start_response)


app.wsgi_app = TokenPrefix(app.wsgi_app)
log = logging.getLogger("gohub")
session = requests.Session()
rds = None
_locks, _locks_guard, _db_lock = {}, threading.Lock(), threading.Lock()
_pool, _pool_lock = None, threading.Lock()


# ---------- database (SQLite or PostgreSQL) ----------
def _psycopg():
    try:
        import psycopg
    except ImportError:
        raise RuntimeError("DATABASE_URL points to PostgreSQL but psycopg is not installed. Install it with: "
                           "pip install 'psycopg[binary,pool]'  (uv: uv add 'psycopg[binary,pool]')") from None
    return psycopg


@contextmanager
def _pg_conn():
    """A PostgreSQL connection from a pool (psycopg_pool), or a short-lived one when the pool package is missing."""
    global _pool
    psycopg = _psycopg()
    from psycopg.rows import dict_row
    try:
        from psycopg_pool import ConnectionPool
    except ImportError:
        with psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=True) as conn:
            yield conn
        return
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=int(env("DB_POOL_MAX", "10")), open=True,
                                       kwargs={"row_factory": dict_row, "autocommit": True})
    with _pool.connection() as conn:
        yield conn


def db(sql, args=(), write=False):
    """Run SQL written with '?' placeholders on either backend; returns a list of dicts."""
    if IS_PG:
        psycopg = _psycopg()
        for attempt in (1, 2):
            try:
                with _pg_conn() as conn:
                    cur = conn.execute(sql.replace("?", "%s"), args)
                    return list(cur.fetchall()) if cur.description else []
            except psycopg.OperationalError:
                if attempt == 2:
                    raise
    with _db_lock, closing(sqlite3.connect(DB_PATH, timeout=30)) as c:
        c.row_factory = sqlite3.Row
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
        if write:
            c.commit()
        return rows


def init_db():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not IS_PG:  # WAL: several gunicorn workers can read while one writes
        with closing(sqlite3.connect(DB_PATH, timeout=30)) as c:
            c.execute("PRAGMA journal_mode=WAL")
    for stmt in (
        "CREATE TABLE IF NOT EXISTS entries(rel TEXT PRIMARY KEY, module TEXT, version TEXT, kind TEXT, "
        "size BIGINT, hits BIGINT DEFAULT 0, cached_at DOUBLE PRECISION, last_hit DOUBLE PRECISION)",
        "CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value BIGINT DEFAULT 0)",
        "CREATE TABLE IF NOT EXISTS daily(module TEXT, day TEXT, hits BIGINT DEFAULT 0, PRIMARY KEY(module, day))",
        "CREATE INDEX IF NOT EXISTS entries_module ON entries(module)",
    ):
        try:
            db(stmt, write=True)
        except Exception:  # several workers creating the same table at once: the loser just retries
            if not IS_PG:
                raise
            time.sleep(0.5)
            db(stmt, write=True)


def add_counter(name, n=1):
    db("INSERT INTO counters(name,value) VALUES(?,?) "
       "ON CONFLICT(name) DO UPDATE SET value=counters.value+excluded.value", (name, n), write=True)


def add_daily(module, day, n=1):
    db("INSERT INTO daily(module,day,hits) VALUES(?,?,?) ON CONFLICT(module,day) DO UPDATE SET "
       "hits=daily.hits+excluded.hits", (module, day, n), write=True)


# ---------- Redis (optional, always degrades gracefully) ----------
def init_redis():
    global rds
    if not REDIS_URL:
        return
    try:
        import redis
    except ImportError:
        log.error("REDIS_URL is set but the redis package is not installed, so Redis is DISABLED. Install it with: "
                  "pip install redis  (uv: uv add redis)")
        return
    rds = redis.Redis.from_url(REDIS_URL, socket_timeout=2, socket_connect_timeout=2)
    try:
        rds.ping()
    except Exception as e:
        log.warning("redis not reachable at startup (will retry per request): %s", e)
    if FLUSH_INTERVAL > 0:
        threading.Thread(target=_flusher, daemon=True).start()


def rcall(fn, *a, **kw):
    if rds is None:
        return None
    try:
        return getattr(rds, fn)(*a, **kw)
    except Exception as e:
        log.warning("redis %s failed: %s", fn, e)
        return None


def _flusher():
    while True:
        time.sleep(FLUSH_INTERVAL)
        flush_counters()


def flush_counters():
    """Move counters buffered in Redis into the SQL database (atomic read-and-delete)."""
    if rds is None:
        return
    try:
        pipe = rds.pipeline(transaction=True)
        for key in ("gohub:counters", "gohub:hits", "gohub:daily"):
            pipe.hgetall(key)
            pipe.delete(key)
        counters, _, hits, _, daily, _ = pipe.execute()
    except Exception as e:
        log.warning("redis flush failed: %s", e)
        return
    now = time.time()
    for k, v in counters.items():
        add_counter(k.decode(), int(v))
    for k, v in hits.items():
        db("UPDATE entries SET hits=hits+?, last_hit=? WHERE rel=?", (int(v), now, k.decode()), write=True)
    for k, v in daily.items():
        module, _, day = k.decode().partition("\t")
        add_daily(module, day, int(v))


def bump(name):
    if rcall("hincrby", "gohub:counters", name, 1) is None:
        add_counter(name)


def bump_daily(module):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if rcall("hincrby", "gohub:daily", f"{module}\t{day}", 1) is None:
        add_daily(module, day)


def record_hit(rel, kind):
    if kind in ("list", "latest"):
        return
    if rcall("hincrby", "gohub:hits", rel, 1) is None:
        db("UPDATE entries SET hits=hits+1,last_hit=? WHERE rel=?", (time.time(), rel), write=True)


def cached_json(key, ttl, build):
    raw = rcall("get", key)
    if raw is None:
        raw = json.dumps(build())
        rcall("setex", key, ttl, raw)
    return Response(raw, content_type="application/json")


# ---------- helpers ----------
def lock_for(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def decode(m):  # "github.com/!burnt!sushi/toml" -> "github.com/BurntSushi/toml"
    return re.sub(r"!([a-z])", lambda x: x.group(1).upper(), m)


def encode(m):
    return re.sub(r"[A-Z]", lambda x: "!" + x.group().lower(), m)


class NotFound(Exception): pass
class Unavailable(Exception): pass


def fetch(rel, mutable=False, ups=None, kind="mod", module="", version="", urel=None):
    """Return (Path, hit). Streams upstream -> disk atomically; tries each upstream in order."""
    dest = CACHE_DIR / rel
    if dest.exists() and not (mutable and time.time() - dest.stat().st_mtime > MUTABLE_TTL):
        return dest, True
    with lock_for(rel):
        if dest.exists() and not (mutable and time.time() - dest.stat().st_mtime > MUTABLE_TTL):
            return dest, True
        missing = False
        for up in ups or UPSTREAMS:
            try:
                r = session.get(f"{up}/{urel or rel}", stream=True, timeout=TIMEOUT)
            except requests.RequestException as e:
                log.warning("upstream %s failed: %s", up, e)
                continue
            if r.status_code in (404, 410):
                missing = True
                r.close()
                continue
            if r.status_code != 200:
                r.close()
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + f".{os.getpid()}.tmp")
            with open(tmp, "wb") as f:
                f.writelines(r.iter_content(65536))
            os.replace(tmp, dest)
            if module:
                now = time.time()
                db("INSERT INTO entries(rel,module,version,kind,size,hits,cached_at,last_hit) VALUES(?,?,?,?,?,0,?,?) "
                   "ON CONFLICT(rel) DO UPDATE SET size=excluded.size, cached_at=excluded.cached_at, "
                   "last_hit=excluded.last_hit",
                   (rel, module, version, kind, dest.stat().st_size, now, now), write=True)
            return dest, False
        if dest.exists():  # stale-if-error
            return dest, True
        raise NotFound if missing else Unavailable


def _decorate(resp, mutable, state):
    resp.headers["Cache-Control"] = f"public, max-age={MUTABLE_TTL if mutable else 31536000}"
    resp.headers["X-Gohub-Cache"] = state
    return resp


def serve(rel, kind, mutable=False, **kw):
    rkey = f"gohub:obj:{rel}"
    if kind in SMALL:
        data = rcall("get", rkey)
        if data is not None:
            bump("hits")
            record_hit(rel, kind)
            return _decorate(Response(data, content_type=MIME[kind]), mutable, "HIT-REDIS")
    try:
        path, hit = fetch(rel, mutable, kind=kind, **kw)
    except NotFound:
        abort(404, "not found upstream")
    except Unavailable:
        abort(502, "all upstreams unavailable")
    bump("hits" if hit else "misses")
    record_hit(rel, kind)
    if kind == "zip" and kw.get("module"):
        bump_daily(kw["module"])
    if rds is not None and kind in SMALL and path.stat().st_size <= REDIS_MAX_OBJECT:
        rcall("setex", rkey, MUTABLE_TTL if mutable else REDIS_TTL, path.read_bytes())
    return _decorate(send_file(path, mimetype=MIME[kind], conditional=True), mutable, "HIT" if hit else "MISS")


# ---------- access control ----------
def is_proxy_path(path):
    return "/@v/" in path or path.endswith("/@latest") or path.startswith("/sumdb/")


def _basic_ok():
    a = request.authorization
    return bool(a and a.username in AUTH_USERS
                and hmac.compare_digest(AUTH_USERS[a.username].encode(), (a.password or "").encode()))


def _client_ip():
    try:
        ip = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return None
    return ip.ipv4_mapped if ip.version == 6 and ip.ipv4_mapped else ip


_denied = set()


def _deny_proxy(ip):
    if str(ip) not in _denied and len(_denied) < 1000:
        _denied.add(str(ip))
        log.warning("proxy access DENIED for %s (first request: %s). Add its network to ALLOWED_NETS "
                    "(Docker builds usually come from 172.16.0.0/12), or give the client a /t/<token>/ URL "
                    "(PROXY_TOKENS).", ip, request.path)
    return Response(f"forbidden: {ip} may not use this proxy.\nAsk the administrator to add its network to "
                    "ALLOWED_NETS, or to give you a URL with a /t/<token>/ prefix.\n", 403, mimetype="text/plain")


def _need_login():
    return Response("authentication required", 401, {"WWW-Authenticate": 'Basic realm="gohub"'})


@app.before_request
def _gate():
    path = request.path
    if path == "/healthz" or path.startswith("/static/"):
        return None
    login_on_proxy = bool(AUTH_USERS) and AUTH_SCOPE == "all"
    if is_proxy_path(path):
        if not (ALLOWED_NETS or PROXY_TOKENS or login_on_proxy):
            return None
        ip = _client_ip()
        if (request.environ.get("gohub.token_ok") or (ip is not None and any(ip in n for n in ALLOWED_NETS))
                or (login_on_proxy and _basic_ok())):
            return None
        return _need_login() if login_on_proxy and not (ALLOWED_NETS or PROXY_TOKENS) else _deny_proxy(ip)
    if AUTH_USERS and not _basic_ok():
        return _need_login()
    return None


@app.after_request
def _security_headers(resp):
    if resp.mimetype == "text/html":
        csp = _CSP.replace("img-src 'self' data:", "img-src 'self' data: https:") if g.get("remote_images") else _CSP
        resp.headers["Content-Security-Policy"] = csp
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
    return resp


# ---------- GOPROXY protocol ----------
@app.route("/<path:p>")
def goproxy(p):
    if p.endswith("/@latest"):
        mod = p[:-8]
        if not MOD_RE.fullmatch(mod) or ".." in mod: abort(400)
        return serve(p, "latest", mutable=True)
    if "/@v/" not in p: abort(404)
    mod, _, tail = p.partition("/@v/")
    if not MOD_RE.fullmatch(mod) or ".." in mod: abort(400)
    if tail == "list":
        return serve(p, "list", mutable=True)
    m = re.fullmatch(r"(.+)\.(info|mod|zip)", tail)
    if not m: abort(400)
    rev, ext = m.groups()
    semver = bool(VER_RE.fullmatch(rev))
    if (ext != "info" and not semver) or (not semver and not REV_RE.fullmatch(rev)): abort(400)
    # `go get mod@master` or `@<commit>` asks for <rev>.info: movable, so cached briefly and never listed.
    return serve(p, ext, mutable=not semver, module=decode(mod) if semver else "", version=rev)


@app.route("/sumdb/sum.golang.org/<path:p>")
def sumdb(p):
    if p == "supported":
        return Response("", 200)
    if ".." in p: abort(400)
    try:
        path, _ = fetch(f"sumdb/{p}", mutable=p.startswith("latest"), ups=[SUMDB], kind="sumdb", urel=p)
    except (NotFound, Unavailable):
        abort(502)
    return send_file(path, mimetype=MIME["sumdb"])


# ---------- catalog ----------
def catalog_stats():
    t = db("SELECT COUNT(DISTINCT module) AS modules, COUNT(*) AS files, "
           "CAST(COALESCE(SUM(size),0) AS BIGINT) AS size FROM entries")[0]
    n = db("SELECT COUNT(*) AS n FROM (SELECT DISTINCT module, version FROM entries) AS t")[0]["n"]
    return SimpleNamespace(modules=t["modules"], files=t["files"], size=int(t["size"]), versions=n)


def list_modules(q, sort, desc, page, per_page):
    where, args = ("WHERE LOWER(module) LIKE ?", (f"%{q.lower()}%",)) if q else ("", ())
    lst = Listing(total=db(f"SELECT COUNT(DISTINCT module) AS n FROM entries {where}", args)[0]["n"], per_page=per_page)
    lst.page = min(max(1, page), lst.pages)
    col = SORTS.get(sort, "module")
    order = f"{col} {'DESC' if desc else 'ASC'}" + ("" if col == "module" else ", module ASC")
    rows = db("SELECT module AS name, COUNT(DISTINCT version) AS versions, COUNT(*) AS files, "
              "CAST(SUM(size) AS BIGINT) AS size, MAX(cached_at) AS updated FROM entries "
              f"{where} GROUP BY module ORDER BY {order} LIMIT ? OFFSET ?",
              (*args, per_page, (lst.page - 1) * per_page))
    latest = {}
    if rows:
        marks = ",".join("?" * len(rows))
        vs = {}
        for r in db(f"SELECT DISTINCT module, version FROM entries WHERE module IN ({marks})",
                    tuple(r["name"] for r in rows)):
            vs.setdefault(r["module"], []).append(r["version"])
        latest = {m: latest_of(v) for m, v in vs.items()}
    lst.items = [SimpleNamespace(**r, latest=latest.get(r["name"])) for r in rows]
    return lst


def resolve_module(name):
    names = [r["module"] for r in db("SELECT DISTINCT module FROM entries WHERE LOWER(module)=?", (name.lower(),))]
    return name if name in names else (names[0] if names else None)


def _read(path, limit=20000):
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


@lru_cache(maxsize=64)
def _docs(zpath, mtime_ns, size, canon, ver):
    """README, licence and package list of one cached zip. Cached per file version: opening and rendering
    is the expensive part of a page view."""
    zm = zip_meta(Path(zpath), canon, ver)
    blob, raw = repo_bases(canon, ver)
    zm["readme_html"] = render_readme(zm["readme"], zm["readme_name"], blob, raw) if zm["readme"] else None
    return zm


def module_detail(name, want=None, page=1):
    """Everything cached for one module: releases, files, dependencies, README, licence, local download stats."""
    canon = resolve_module(name)
    if not canon:
        return None
    rows = db("SELECT version, kind, size, hits, cached_at FROM entries WHERE module=?", (canon,))
    enc = encode(canon)
    vdir = CACHE_DIR / enc / "@v"
    vers = {}
    for r in rows:
        v = vers.setdefault(r["version"], dict(version=r["version"], size=0, hits=0, cached_at=0.0, files=[]))
        v["size"] += int(r["size"] or 0)
        v["hits"] += int(r["hits"] or 0)
        v["cached_at"] = max(v["cached_at"], r["cached_at"] or 0)
        v["files"].append(dict(filename=f"{r['version']}.{r['kind']}", version=r["version"], kind=r["kind"],
                               size=int(r["size"] or 0), added=r["cached_at"] or 0,
                               url=f"/{enc}/@v/{r['version']}.{r['kind']}"))
    ordered = sorted(vers.values(), key=lambda x: vkey(x["version"]), reverse=True)
    latest = latest_of(list(vers))
    for i, v in enumerate(ordered):
        v.update(latest=v["version"] == latest, pre=is_pre(v["version"]), released="")
        v["files"].sort(key=lambda f: f["kind"])
        if i < 100:
            try:
                v["released"] = json.loads(_read(vdir / f"{v['version']}.info")).get("Time", "")
            except ValueError:
                pass
    shown = vers.get(want or latest)
    d = dict(name=canon, versions=ordered, latest=latest, shown=shown,
             is_latest=bool(shown) and shown["version"] == latest)
    if shown is None:
        return d
    ver = shown["version"]
    mod_text = _read(vdir / f"{ver}.mod")
    deps = dict(direct=[], indirect=[])
    for line in mod_text.splitlines():
        m = SUM_RE.match(line)
        if m and m.group(1) not in ("retract", "go", "toolchain", "module"):
            deps["indirect" if "// indirect" in line else "direct"].append(dict(module=m.group(1), version=m.group(2)))
    wanted = {x["module"].lower() for k in deps.values() for x in k}
    have = set()
    if wanted:
        names = sorted(wanted)[:300]
        have = {r["module"].lower() for r in db(
            f"SELECT DISTINCT module FROM entries WHERE LOWER(module) IN ({','.join('?' * len(names))})", tuple(names))}
    for k in deps.values():
        for x in k:
            x["cached"] = x["module"].lower() in have
    zpath = vdir / f"{ver}.zip"
    zm = None
    if zpath.is_file():
        st = zpath.stat()
        zm = _docs(str(zpath), st.st_mtime_ns, st.st_size, canon, ver)
    go = re.search(r"^go\s+(\S+)", mod_text, re.M)
    today = datetime.now(timezone.utc).date()
    daily = [[r["day"], int(r["hits"])] for r in db(
        "SELECT day, hits FROM daily WHERE module=? AND day>=? ORDER BY day",
        (canon, (today - timedelta(days=89)).isoformat()))]

    def since(days):
        cut = (today - timedelta(days=days - 1)).isoformat()
        return sum(h for day, h in daily if day >= cut)
    allf = [f for v in ordered for f in v["files"]]
    pages = max(1, -(-len(allf) // FILES_PER_PAGE))
    page = min(max(1, page), pages)
    d.update(
        mod=mod_text, deps=deps, go=go.group(1) if go else "", repo=repo_url(canon),
        license=zm["license"] if zm else "", packages=zm["packages"] if zm else [],
        zip_files=zm["files"] if zm else 0, unpacked=zm["unpacked"] if zm else 0,
        readme=zm["readme"] if zm else "", readme_name=zm["readme_name"] if zm else "",
        readme_html=zm["readme_html"] if zm else None,
        stats=SimpleNamespace(day=since(1), week=since(7), month=since(30), total=sum(v["hits"] for v in ordered)),
        chart=sparkline(daily), chart_days=len(daily),
        all_files=allf[(page - 1) * FILES_PER_PAGE: page * FILES_PER_PAGE], files_total=len(allf),
        page=page, pages=pages, first=(page - 1) * FILES_PER_PAGE + 1, last=min(len(allf), page * FILES_PER_PAGE),
    )
    return d


# ---------- UI ----------
def _server_urls():
    base = request.host_url.rstrip("/")
    return dict(base_url=base, goproxy=base, auth_enabled=bool(AUTH_USERS),
                proxy_restricted=bool(ALLOWED_NETS or PROXY_TOKENS))


@app.template_filter("filesize")
def _f_filesize(v): return human_size(v)
@app.template_filter("compact")
def _f_compact(v): return compact_number(v)
@app.template_filter("thousands")
def _f_thousands(v): return f"{int(v):,}"
@app.template_filter("ago")
def _f_ago(v): return time_ago(to_utc(v).timestamp())
@app.template_filter("utc_iso")
def _f_utc_iso(v): return to_utc(v).isoformat(timespec="seconds")
@app.template_filter("utc_text")
def _f_utc_text(v): return to_utc(v).strftime("%Y-%m-%d %H:%M UTC")
@app.template_filter("iso_date")
def _f_iso_date(v): return iso_date(v)
@app.template_filter("iso_text")
def _f_iso_text(v):
    p = parse_iso(v)
    return p.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if p else ""


@app.context_processor
def _globals():
    def static_url(filename):
        return url_for("static", filename=filename, v=VERSION)

    def project_url(name, version=None, **kw):
        return url_for("project", spec=name + (f"@{version}" if version else ""), **kw)
    return dict(gh_version=VERSION, repo_url=REPO_URL, static_url=static_url, project_url=project_url,
                author="Hadi Cahyadi", email="cumulus13@gmail.com", **_server_urls())


def _default_direction(sort):
    return "asc" if sort == "name" else "desc"


def _list_state():
    sort = request.args.get("sort", "name")
    sort = sort if sort in SORTS else "name"
    d = request.args.get("dir", "")
    return {"q": request.args.get("q", "").strip()[:100], "sort": sort,
            "dir": d if d in ("asc", "desc") else _default_direction(sort),
            "page": max(1, request.args.get("page", 1, type=int) or 1)}


def _list_url(state, **changes):
    m = dict(state, **changes)
    sort = str(m["sort"])
    params = {"q": m["q"] or None,
              "sort": sort if sort != "name" or m["dir"] != "asc" else None,
              "dir": m["dir"] if m["dir"] != _default_direction(sort) else None,
              "page": m["page"] if int(m["page"]) > 1 else None}
    return url_for("index", **{k: v for k, v in params.items() if v is not None})


@app.route("/")
def index():
    state = _list_state()
    listing = list_modules(state["q"], state["sort"], state["dir"] == "desc", state["page"], UI_PER_PAGE)
    state["page"] = listing.page
    cmd_pkg, upstream_note = PLACEHOLDER, False
    if state["q"]:
        exact = resolve_module(state["q"])
        if exact:
            cmd_pkg = exact
        elif listing.total == 1:
            cmd_pkg = listing.items[0].name
        elif listing.total == 0 and valid_module_name(state["q"]):
            cmd_pkg, upstream_note = state["q"], True

    def sort_url(column):
        flip = state["sort"] == column
        direction = ("asc" if state["dir"] == "desc" else "desc") if flip else _default_direction(column)
        return _list_url(state, sort=column, dir=direction, page=1)
    return render_template(
        "index.html", listing=listing, stats=catalog_stats(), state=state, command_package=cmd_pkg,
        upstream_note=upstream_note, numbers=page_numbers(listing.page, listing.pages),
        page_url=lambda n: _list_url(state, page=n), sort_url=sort_url, clear_url=url_for("index"),
        aria_sort=lambda c: (("ascending" if state["dir"] == "asc" else "descending")
                             if state["sort"] == c else "none"),
    )


def _split_spec(spec):
    name, _, want = spec.strip("/").partition("@")
    name = name.strip("/")
    if not valid_module_name(name) or (want and not VER_RE.fullmatch(want)):
        abort(404, "That is not a valid module path or version.")
    return name, want or None


@app.route("/project/<path:spec>")
def project(spec):
    name, want = _split_spec(spec)
    d = module_detail(name, want, request.args.get("page", 1, type=int) or 1)
    if d is None:
        abort(404, f"No module named {name!r} is cached on this server.")
    if d["shown"] is None:
        abort(404, f"{d['name']} has no cached version {want!r}.")
    g.remote_images = bool(d["readme_html"])
    shown = d["shown"]["version"]
    return render_template(
        "package.html", d=d, shown=shown, install_target=f"{d['name']}@{shown}" if want else d["name"],
        numbers=page_numbers(d["page"], d["pages"]),
        page_url=lambda n: project_url_for(d["name"], want, n),
    )


def project_url_for(name, version, page):
    return url_for("project", spec=name + (f"@{version}" if version else ""), **({"page": page} if page > 1 else {}))


@app.errorhandler(404)
def _not_found(e):
    if is_proxy_path(request.path) or request.path.startswith("/api/") or not request.accept_mimetypes.accept_html:
        return e
    desc = getattr(e, "description", "") or ""
    msg = desc if desc and not desc.startswith("The requested URL") else "That address does not exist on this server."
    return make_response(render_template("error.html", heading="Page not found", message=msg), 404)


@app.route("/favicon.ico")
def favicon():
    if FAVICON_PATH.is_file():
        return send_file(FAVICON_PATH.resolve(), conditional=True)
    abort(404)


@app.route("/healthz")
def healthz():
    try:
        db_ok = db("SELECT 1 AS ok")[0]["ok"] == 1
    except Exception:
        db_ok = False
    checks = {"cache_dir_writable": os.access(CACHE_DIR, os.W_OK), "database": db_ok}
    healthy = all(checks.values())
    if rds is not None:
        checks["redis"] = rcall("ping") is True  # reported only: the site works without Redis
    resp = jsonify(status="ok" if healthy else "degraded", version=VERSION, checks=checks,
                   backend="postgresql" if IS_PG else "sqlite", upstreams=UPSTREAMS)
    resp.status_code = 200 if healthy else 503
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------- JSON API ----------
@app.route("/api/stats")
def stats():
    flush_counters()

    def build():
        c = {r["name"]: r["value"] for r in db("SELECT name, value FROM counters")}
        s = catalog_stats()
        h, m = int(c.get("hits", 0)), int(c.get("misses", 0))
        return dict(modules=s.modules, versions=s.versions, files=s.files, bytes=s.size, hits=h, misses=m,
                    hit_ratio=round(h / (h + m), 3) if h + m else 0, upstreams=UPSTREAMS,
                    database="postgresql" if IS_PG else "sqlite", redis=rds is not None)
    return cached_json("gohub:api:stats", API_CACHE_TTL, build)


@app.route("/api/modules")
def modules():
    q = request.args.get("q", "").strip()[:100]

    def build():
        lst = list_modules(q, "updated", True, 1, 100)
        return [dict(module=i.name, latest=i.latest, versions=i.versions, files=i.files, size=i.size,
                     updated=i.updated) for i in lst.items]
    return cached_json(f"gohub:api:modules:{q}", API_CACHE_TTL, build)


@app.route("/api/module/<path:spec>")
def api_module(spec):
    name, want = _split_spec(spec)
    d = module_detail(name, want)
    if d is None or d["shown"] is None:
        abort(404)
    for k in ("mod", "readme", "readme_html", "all_files"):
        d.pop(k, None)
    d["stats"] = vars(d["stats"])
    return jsonify(d)


def _admin():
    if not ADMIN_TOKEN or request.headers.get("Authorization") != f"Bearer {ADMIN_TOKEN}":
        abort(401)


@app.route("/api/cache/<path:module>", methods=["DELETE"])
def purge(module):
    _admin()
    mod = encode(module)
    if not MOD_RE.fullmatch(mod) or ".." in mod: abort(400)
    shutil.rmtree(CACHE_DIR / mod, ignore_errors=True)
    db("DELETE FROM entries WHERE module=?", (module,), write=True)
    db("DELETE FROM daily WHERE module=?", (module,), write=True)
    if rds is not None:
        try:
            for k in rds.scan_iter(match=f"gohub:obj:{mod}/*"):
                rds.delete(k)
            rds.delete("gohub:api:stats")
        except Exception as e:
            log.warning("redis purge failed: %s", e)
    return jsonify(purged=module)


@app.route("/api/prefetch", methods=["POST"])
def prefetch():
    """Warm the cache: POST text of go.sum or go.mod ('module vX.Y.Z' lines, hashes optional; max 2000 lines)."""
    pairs = set()
    for line in request.get_data(as_text=True).splitlines()[:2000]:
        m = SUM_RE.match(line)
        if not m: continue
        mod, ver = encode(m.group(1)), m.group(2)
        if MOD_RE.fullmatch(mod) and ".." not in mod and VER_RE.fullmatch(ver):
            pairs.add((mod, ver))

    def work():
        for mod, ver in sorted(pairs):
            for ext in ("info", "mod", "zip"):
                try:
                    fetch(f"{mod}/@v/{ver}.{ext}", kind=ext, module=decode(mod), version=ver)
                except Exception as e:  # noqa: BLE001
                    log.warning("prefetch %s@%s.%s: %s", mod, ver, ext, e)
    threading.Thread(target=work, daemon=True).start()
    return jsonify(queued=len(pairs)), 202


def _startup_checks():
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for t in _tokens:
        if t not in PROXY_TOKENS:
            log.warning("PROXY_TOKENS: a token was ignored (use 8-128 characters from A-Z a-z 0-9 . _ ~ -)")
    if ALLOWED_NETS:
        log.info("proxy paths limited to %s; Docker builds come from the Docker bridge network (usually "
                 "172.16.0.0/12), clients behind a reverse proxy need TRUST_PROXY=1", ", ".join(map(str, ALLOWED_NETS)))
    if PROXY_TOKENS:
        log.info("%d proxy token(s) active: clients use GOPROXY=http://<host>:<port>/t/<token>,direct",
                 len(PROXY_TOKENS))
    if AUTH_USERS and AUTH_SCOPE == "all":
        log.warning("AUTH_SCOPE=all: the go command refuses to send credentials over plain http. "
                    "Serve gohub over https, or use ALLOWED_NETS / PROXY_TOKENS.")
    if IS_PG:
        log.info("database: PostgreSQL")


init_db()
init_redis()
_startup_checks()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(env("PORT", "5004")))
