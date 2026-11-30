"""gohub_flask - caching Go module proxy (GOPROXY protocol) with a modern web UI."""
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from envdot import load_env
load_env()
import requests
from flask import Flask, Response, abort, jsonify, render_template, request, send_file

FAVICON_PATH = Path(os.getenv("FAVICON_PATH", "./templates/favicon/logo_500_16.ico"))
CACHE_DIR = Path(os.getenv("CACHE_DIR", "./data/cache"))
DB_PATH = Path(os.getenv("DB_PATH", "./data/gohub.db"))
# # UPSTREAMS = [u.strip().rstrip("/") for u in os.getenv(
#     "UPSTREAMS", "https://proxy.golang.org,https://goproxy.io").split(",") if u.strip()]
UPSTREAMS = os.getenv("UPSTREAMS", ["https://proxy.golang.org,https://goproxy.io"], cast_type=list)
SUMDB = os.getenv("SUMDB_UPSTREAM", "https://sum.golang.org").rstrip("/")
MUTABLE_TTL = int(os.getenv("MUTABLE_TTL", "300"))  # seconds for @v/list and @latest
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
TIMEOUT = (10, 120)

MOD_RE = re.compile(r"^[A-Za-z0-9._~!/-]+$")
VER_RE = re.compile(r"^v[0-9A-Za-z.+!_-]+$")
MIME = {"info": "application/json", "mod": "text/plain; charset=utf-8",
        "zip": "application/zip", "list": "text/plain; charset=utf-8",
        "latest": "application/json", "sumdb": "text/plain; charset=utf-8"}

app = Flask(__name__)
log = logging.getLogger("gohub")
session = requests.Session()
_locks, _locks_guard, _db_lock = {}, threading.Lock(), threading.Lock()


def init_db():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS entries(rel TEXT PRIMARY KEY, module TEXT, version TEXT,
            kind TEXT, size INTEGER, hits INTEGER DEFAULT 0, cached_at REAL, last_hit REAL);
        CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER DEFAULT 0);
        """)
        c.commit()


def db(sql, args=(), write=False):
    with _db_lock, closing(sqlite3.connect(DB_PATH)) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute(sql, args).fetchall()
        if write:
            c.commit()
        return rows


def bump(name):
    db("INSERT INTO counters(name,value) VALUES(?,1) ON CONFLICT(name) DO UPDATE SET value=value+1",
       (name,), write=True)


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
                db("INSERT OR REPLACE INTO entries(rel,module,version,kind,size,hits,cached_at,last_hit) "
                   "VALUES(?,?,?,?,?,COALESCE((SELECT hits FROM entries WHERE rel=?),0),?,?)",
                   (rel, module, version, kind, dest.stat().st_size, rel, time.time(), time.time()), write=True)
            return dest, False
        if dest.exists():  # stale-if-error
            return dest, True
        raise NotFound if missing else Unavailable


def serve(rel, kind, mutable=False, **kw):
    try:
        path, hit = fetch(rel, mutable, kind=kind, **kw)
    except NotFound:
        abort(404, "not found upstream")
    except Unavailable:
        abort(502, "all upstreams unavailable")
    bump("hits" if hit else "misses")
    db("UPDATE entries SET hits=hits+1,last_hit=? WHERE rel=?", (time.time(), rel), write=True)
    resp = send_file(path, mimetype=MIME[kind], conditional=True)
    resp.headers["Cache-Control"] = f"public, max-age={MUTABLE_TTL if mutable else 31536000}"
    resp.headers["X-Gohub-Cache"] = "HIT" if hit else "MISS"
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
    m = re.fullmatch(r"(v.+)\.(info|mod|zip)", tail)
    if not m or not VER_RE.fullmatch(m.group(1)): abort(400)
    return serve(p, m.group(2), module=decode(mod), version=m.group(1))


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


# ---------- UI + API ----------
@app.route("/")
def index():
    return render_template("index.html")

@app.route("/favicon.ico")
def favicon():
    if FAVICON_PATH.is_file():
        return send_file(FAVICON_PATH.resolve(), conditional=True)
    abort(404)

@app.route("/healthz")
def healthz():
    return jsonify(status="ok", upstreams=UPSTREAMS)


@app.route("/api/stats")
def stats():
    c = {r["name"]: r["value"] for r in db("SELECT * FROM counters")}
    t = db("SELECT COUNT(DISTINCT module) m, COUNT(DISTINCT rel) v, COALESCE(SUM(size),0) s "
           "FROM entries WHERE kind='zip'")[0]
    h, m = c.get("hits", 0), c.get("misses", 0)
    return jsonify(modules=t["m"], versions=t["v"], bytes=t["s"], hits=h, misses=m,
                   hit_ratio=round(h / (h + m), 3) if h + m else 0, upstreams=UPSTREAMS)


@app.route("/api/modules")
def modules():
    q = f"%{encode(request.args.get('q', '').strip())}%"
    rows = db("SELECT module, COUNT(DISTINCT version) versions, SUM(size) size, SUM(hits) hits, "
              "MAX(last_hit) last_hit FROM entries WHERE kind='zip' AND module LIKE ? "
              "GROUP BY module ORDER BY last_hit DESC LIMIT 100", (q,))
    return jsonify([dict(r) for r in rows])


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
    return jsonify(purged=module)


@app.route("/api/prefetch", methods=["POST"])
def prefetch():
    """Warm the cache: POST the text of a go.sum file (max 2000 lines)."""
    pairs = set()
    for line in request.get_data(as_text=True).splitlines()[:2000]:
        m = re.match(r"^(\S+)\s+(v\S+?)(?:/go\.mod)?\s+h1:", line)
        if m: pairs.add((encode(m.group(1)), m.group(2)))

    def work():
        for mod, ver in sorted(pairs):
            for ext in ("info", "mod", "zip"):
                try:
                    fetch(f"{mod}/@v/{ver}.{ext}", kind=ext, module=decode(mod), version=ver)
                except Exception as e:  # noqa: BLE001
                    log.warning("prefetch %s@%s.%s: %s", mod, ver, ext, e)
    threading.Thread(target=work, daemon=True).start()
    return jsonify(queued=len(pairs)), 202


init_db()
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5004")))
