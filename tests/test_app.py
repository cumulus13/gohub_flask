import importlib
import io
import tempfile
import zipfile

import pytest


class FakeResp:
    def __init__(self, code, body=b""): self.status_code, self.body = code, body
    def iter_content(self, n): yield self.body
    def close(self): pass


class FakePipe:
    def __init__(self, r): self.r, self.ops = r, []
    def hgetall(self, k): self.ops.append(("hgetall", k)); return self
    def delete(self, k): self.ops.append(("delete", k)); return self
    def execute(self): return [getattr(self.r, op)(k) for op, k in self.ops]


class FakeRedis:
    """Tiny in-memory stand-in for the Redis calls gohub uses."""
    def __init__(self): self.kv, self.h = {}, {}
    def ping(self): return True
    def get(self, k): return self.kv.get(k)
    def setex(self, k, ttl, v): self.kv[k] = v if isinstance(v, bytes) else str(v).encode()
    def hincrby(self, k, f, n=1):
        d = self.h.setdefault(k, {})
        d[f.encode()] = d.get(f.encode(), 0) + n
        return d[f.encode()]
    def hgetall(self, k): return dict(self.h.get(k, {}))
    def delete(self, k): self.kv.pop(k, None); self.h.pop(k, None)
    def pipeline(self, transaction=True): return FakePipe(self)
    def scan_iter(self, match=""): return [k for k in list(self.kv) if k.startswith(match.rstrip("*"))]


@pytest.fixture()
def client(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setenv("CACHE_DIR", d + "/c")
    monkeypatch.setenv("DB_PATH", d + "/db.sqlite")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("AUTH_USERS", raising=False)
    monkeypatch.delenv("ALLOWED_NETS", raising=False)
    monkeypatch.delenv("PROXY_TOKENS", raising=False)
    import app as a
    importlib.reload(a)
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if "missing" in url: return FakeResp(404)
        if url.endswith(".mod"):
            return FakeResp(200, b"module x\n\ngo 1.21\n\nrequire golang.org/x/text v0.18.0 // indirect\n")
        if url.endswith(".info"): return FakeResp(200, b'{"Version":"v1.2.0","Time":"2024-09-10T00:00:00Z"}')
        return FakeResp(200, getattr(a, "zip_body", b"PK"))
    monkeypatch.setattr(a.session, "get", fake_get)
    a.calls = calls
    return a.app.test_client(), a


def test_cache_miss_then_hit(client):
    c, app = client
    r1 = c.get("/github.com/x/y/@v/v1.0.0.info")
    r2 = c.get("/github.com/x/y/@v/v1.0.0.info")
    assert r1.headers["X-Gohub-Cache"] == "MISS" and r2.headers["X-Gohub-Cache"] == "HIT"
    assert len(app.calls) == 1
    assert c.get("/api/stats").json["hits"] == 1


def test_404_and_bad_path(client):
    c, _ = client
    assert c.get("/missing/mod/@v/v1.0.0.mod").status_code == 404
    assert c.get("/a/b/@v/notaversion.zip").status_code == 400


def test_sumdb_supported(client):
    assert client[0].get("/sumdb/sum.golang.org/supported").status_code == 200


def test_redis_layer(client):
    c, app = client
    app.rds = FakeRedis()
    assert c.get("/github.com/x/y/@v/v1.0.0.info").headers["X-Gohub-Cache"] == "MISS"
    assert c.get("/github.com/x/y/@v/v1.0.0.info").headers["X-Gohub-Cache"] == "HIT-REDIS"
    assert len(app.calls) == 1
    s = c.get("/api/stats").json  # flushes Redis counters into the database
    assert (s["hits"], s["misses"], s["redis"]) == (1, 1, True)
    assert c.get("/healthz").json["checks"]["redis"] is True


class SyncThread:
    """Runs the target inline so the test never leaves background network calls behind."""
    def __init__(self, target, daemon=None): self.target = target
    def start(self): self.target()


def test_prefetch_parses_go_sum_and_go_mod(client, monkeypatch):
    c, app = client
    monkeypatch.setattr(app.threading, "Thread", SyncThread)
    body = ("github.com/jackc/pgx/v5 v5.7.1\n"
            "golang.org/x/crypto v0.28.0 h1:abc=\n"
            "golang.org/x/crypto v0.28.0/go.mod h1:def=\n"
            "\tgithub.com/redis/go-redis/v9 v9.7.0 // indirect\n"
            "go 1.22\n../../etc v1.0.0\n")
    assert c.post("/api/prefetch", data=body).json["queued"] == 3


def _fill(c, mod="github.com/!burnt!sushi/toml", ver="v1.2.0"):
    for ext in ("info", "mod", "zip"):
        c.get(f"/{mod}/@v/{ver}.{ext}")


def test_project_detail_page(client):
    c, app = client
    _fill(c)
    r = c.get("/project/github.com/BurntSushi/toml")
    assert r.status_code == 200 and b"v1.2.0" in r.data and b"toml/@v/v1.2.0.zip" in r.data
    assert b"golang.org/x/text" in r.data and b"Sep 10, 2024" in r.data
    assert "Content-Security-Policy" in r.headers
    assert c.get("/project/github.com/burntsushi/toml@v1.2.0").status_code == 200  # case-insensitive lookup
    j = c.get("/api/module/github.com/BurntSushi/toml").json
    assert j["shown"]["version"] == "v1.2.0" and len(j["shown"]["files"]) == 3
    html = {"Accept": "text/html"}
    assert c.get("/project/github.com/none/none", headers=html).status_code == 404
    assert c.get("/project/github.com/BurntSushi/toml@v9.9.9", headers=html).status_code == 404
    assert c.get("/project/a/../b", headers=html).status_code in (404, 400)


def test_index_search_sort_and_static(client):
    c, _ = client
    _fill(c)
    assert b"BurntSushi/toml" in c.get("/").data
    assert b"1 of 1" in c.get("/?q=toml&sort=size&dir=desc").data
    assert b"No modules" in c.get("/?q=zzz").data
    assert c.get("/static/css/gohub.css").status_code == 200


def test_branch_query_is_served_but_not_listed(client):
    c, app = client
    r = c.get("/github.com/x/y/@v/master.info")
    assert r.status_code == 200 and b"v1.2.0" in r.data
    assert c.get("/github.com/x/y/@v/master.zip").status_code == 400
    assert app.catalog_stats().modules == 0


def test_basic_auth_scope_ui_leaves_proxy_open(client):
    c, app = client
    app.AUTH_USERS = {"u": "p"}
    assert c.get("/api/stats").status_code == 401 and c.get("/").status_code == 401
    assert c.get("/healthz").status_code == 200 and c.get("/static/css/gohub.css").status_code == 200
    # the go command cannot send credentials over http, so proxy paths stay open by default
    assert c.get("/github.com/x/y/@v/v1.0.0.info").status_code == 200
    assert c.get("/api/stats", headers={"Authorization": "Basic dTpw"}).status_code == 200  # u:p


def test_basic_auth_scope_all(client):
    c, app = client
    app.AUTH_USERS, app.AUTH_SCOPE = {"u": "p"}, "all"
    assert c.get("/github.com/x/y/@v/v1.0.0.info").status_code == 401
    assert c.get("/github.com/x/y/@v/v1.0.0.info", headers={"Authorization": "Basic dTpw"}).status_code == 200


def test_allowed_nets(client):
    c, app = client
    app.ALLOWED_NETS = app.parse_nets("10.0.0.0/8")
    assert c.get("/github.com/x/y/@v/v1.0.0.info").status_code == 403
    assert c.get("/").status_code == 200  # the UI is not restricted by ALLOWED_NETS
    app.ALLOWED_NETS = app.parse_nets("127.0.0.0/8, ::1")
    assert c.get("/github.com/x/y/@v/v1.0.0.info").status_code == 200


def test_helpers():
    import helpers as h
    assert h.latest_of(["v1.0.0", "v1.2.0-rc.1", "v1.1.0"]) == "v1.1.0"
    assert h.latest_of(["v0.0.0-20240101-abc", "v0.1.0-beta"]) == "v0.1.0-beta"
    assert h.human_size(12345) == "12.3 kB" and h.compact_number(56789) == "56.8k"
    assert h.page_numbers(5, 20) == [1, 2, 3, 4, 5, 6, 7, None, 20]
    assert h.sparkline([["2026-01-01", 1]]) == "" and h.sparkline([["2026-01-01", 1], ["2026-01-02", 3]])
    assert h.license_name("Permission is hereby granted, free of charge") == "MIT"
    assert h.valid_module_name("github.com/a/b") and not h.valid_module_name("foo")
    assert not h.valid_module_name("a.b/../c")
    assert h.repo_url("github.com/jackc/pgx/v5") == "https://github.com/jackc/pgx"


def _zip(readme, name="README.md", mod="github.com/x/y", ver="v1.0.0"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{mod}@{ver}/{name}", readme)
        z.writestr(f"{mod}@{ver}/LICENSE", "Permission is hereby granted, free of charge, to any person")
        z.writestr(f"{mod}@{ver}/x.go", "package x")
    return buf.getvalue()


def test_readme_is_rendered_as_html_not_shown_as_text(client):
    c, app = client
    app.zip_body = _zip("# Title\n\nSome **bold** text with a [link](https://example.com).\n\n"
                        "```go\nfmt.Println(1 < 2)\n```\n\n<script>alert(1)</script>\n")
    c.get("/github.com/x/y/@v/v1.0.0.zip")
    r = c.get("/project/github.com/x/y")
    html = r.data.decode()
    assert '<h1 id="readme-title">Title</h1>' in html and "<strong>bold</strong>" in html
    assert 'href="https://example.com"' in html and "&lt;" in html and "<script>alert" not in html
    assert "readme-plain" not in html and "MIT" in html
    assert "https:" in r.headers["Content-Security-Policy"].split("img-src")[1].split(";")[0]


def test_plain_text_readme_stays_plain(client):
    c, app = client
    app.zip_body = _zip("just <b>text</b>", name="README")
    c.get("/github.com/x/y/@v/v1.0.0.zip")
    html = c.get("/project/github.com/x/y").data.decode()
    assert "readme-plain" in html and "&lt;b&gt;text" in html


def test_mdlite_is_safe_and_complete():
    import mdlite
    base = "https://github.com/o/r/blob/v1/"
    out = mdlite.render("[a](docs/x.md) ![i](./img/a.png) [js](javascript:alert(1)) <img src=x onerror=alert(1)>",
                        base, "https://raw.githubusercontent.com/o/r/v1/")
    assert 'href="https://github.com/o/r/blob/v1/docs/x.md"' in out
    assert 'src="https://raw.githubusercontent.com/o/r/v1/img/a.png"' in out
    assert "javascript:" not in out and "onerror" not in out
    for evil in ("<svg onload=alert(1)>", "<iframe src=//e></iframe>", "<style>a{}</style>", "[x](data:text/html,x)"):
        o = mdlite.render(evil)
        assert "<svg" not in o and "<iframe" not in o and "<style" not in o and "data:" not in o
    table = mdlite.render("| a | b |\n|:-:|--:|\n| 1 | 2 |")
    assert '<th align="center">a</th>' in table and '<td align="right">2</td>' in table
    assert mdlite.render("* a\n  * b\n* c") == "<ul><li>a\n<ul><li>b</li></ul></li><li>c</li></ul>"
    assert mdlite.render("1. a\n2. b").startswith("<ol><li>a</li>")
    assert mdlite.render("<div>open") == "<div>open</div>" and mdlite.render("</p>x") == "x"


def test_mdlite_hostile_input_is_fast():
    import time

    import mdlite
    start = time.time()
    for payload in ("[a](" * 20000, "*a " * 40000, "`" * 100000, "![[" * 30000):
        mdlite.render(payload)
    assert time.time() - start < 5


def test_proxy_tokens(client):
    c, app = client
    app.PROXY_TOKENS = ["s3cretToken123"]
    assert c.get("/github.com/x/y/@v/v1.0.0.info").status_code == 403
    assert c.get("/t/wrongToken999/github.com/x/y/@v/v1.0.0.info").status_code == 403
    ok = c.get("/t/s3cretToken123/github.com/x/y/@v/v1.0.0.info")
    assert ok.status_code == 200 and b"Version" in ok.data
    assert c.get("/t/s3cretToken123/sumdb/sum.golang.org/supported").status_code == 200
    assert c.get("/").status_code == 200  # the UI is not behind the token


def test_denied_proxy_request_names_the_address(client):
    c, app = client
    app.ALLOWED_NETS = app.parse_nets("10.0.0.0/8")
    r = c.get("/github.com/x/y/@v/v1.0.0.info", environ_overrides={"REMOTE_ADDR": "172.18.0.1"})
    assert r.status_code == 403 and b"172.18.0.1" in r.data and b"ALLOWED_NETS" in r.data
    app.ALLOWED_NETS = app.parse_nets("private")
    assert c.get("/github.com/x/y/@v/v1.0.0.info", environ_overrides={"REMOTE_ADDR": "172.18.0.1"}).status_code == 200
    assert c.get("/github.com/x/y/@v/v1.0.0.info", environ_overrides={"REMOTE_ADDR": "8.8.8.8"}).status_code == 403


def test_config_parsing(client):
    _, app = client
    assert app.env_bool("NOPE_NOT_SET") is False
    import os
    for raw, expect in (("1", True), ("true", True), ("0", False), ("false", False), ("", False), ("No", False)):
        os.environ["GOHUB_T"] = raw
        assert app.env_bool("GOHUB_T") is expect
    os.environ.pop("GOHUB_T")
    try:
        app.parse_nets("10.0.0.0/8, not-a-network")
    except ValueError as e:
        assert "not-a-network" in str(e)
    else:
        raise AssertionError("invalid ALLOWED_NETS must fail loudly")
