import importlib
import tempfile

import pytest


class FakeResp:
    def __init__(self, code, body=b""): self.status_code, self.body = code, body
    def iter_content(self, n): yield self.body
    def close(self): pass


@pytest.fixture()
def client(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setenv("CACHE_DIR", d + "/c"); monkeypatch.setenv("DB_PATH", d + "/db.sqlite")
    import app as a
    importlib.reload(a)
    calls = []
    def fake_get(url, **kw):
        calls.append(url)
        return FakeResp(404) if "missing" in url else FakeResp(200, b'{"Version":"v1.0.0"}')
    monkeypatch.setattr(a.session, "get", fake_get)
    a.app.calls = calls
    return a.app.test_client(), a.app


def test_cache_miss_then_hit(client):
    c, app = client
    r1 = c.get("/github.com/x/y/@v/v1.0.0.info"); r2 = c.get("/github.com/x/y/@v/v1.0.0.info")
    assert r1.headers["X-Gohub-Cache"] == "MISS" and r2.headers["X-Gohub-Cache"] == "HIT"
    assert len(app.calls) == 1
    assert c.get("/api/stats").json["hits"] == 1


def test_404_and_bad_path(client):
    c, _ = client
    assert c.get("/missing/mod/@v/v1.0.0.mod").status_code == 404
    assert c.get("/a/b/@v/notaversion.zip").status_code == 400


def test_sumdb_supported(client):
    assert client[0].get("/sumdb/sum.golang.org/supported").status_code == 200
