# gohub_flask

A caching **Go module proxy** (GOPROXY protocol) built with Flask, in the spirit of pypihub, gemhub and composerhub_flask.


<p align="center">
  <a href="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" target="_blank">
    <img src="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" width="60%" alt="logo">
  </a>
</p>


Language: **English** · [Bahasa Indonesia](README.id.md)

## Why
`go mod download` talks to `proxy.golang.org` on every clean build. On slow or flaky networks this fails with errors such as
`net/http: TLS handshake timeout`. gohub keeps every module on your own disk, so the second build never leaves your LAN.

## Features
- Full GOPROXY protocol: `@v/list`, `@latest`, `.info`, `.mod`, `.zip`
- Checksum database proxy (`/sumdb/sum.golang.org/`), so `GONOSUMDB` is not needed
- Multiple upstreams with automatic fallback (default: proxy.golang.org, then goproxy.io)
- Serves stale data if every upstream is down; atomic downloads; one download per module even under load
- Modern web UI: stats, module search, copy-paste setup command, cache warm-up from `go.sum`
- Admin purge API protected by a bearer token

## Quick start
```bash
docker compose up -d --build       # UI at http://localhost:8080
go env -w GOPROXY=http://localhost:8080,direct
go mod download                    # first run: MISS, next runs: HIT
```
Without Docker: `pip install -r requirements.txt && python app.py`.

## Fix for the Docker build error
Pass the proxy into the build so `go mod download` uses the cache and falls back to the internet:
```dockerfile
FROM golang:1.22-alpine AS build
ARG GOPROXY=https://proxy.golang.org,direct
ENV GOPROXY=$GOPROXY
RUN go mod download
```
```yaml
# docker-compose.yml of your project
build:
  args:
    GOPROXY: http://host.docker.internal:8080,https://proxy.golang.org,direct
  # on Linux add: extra_hosts: ["host.docker.internal:host-gateway"]
```
Go accepts plain `http://` for a proxy; no `GOINSECURE` is needed.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAMS` | `https://proxy.golang.org,https://goproxy.io` | Upstream proxies, tried in order |
| `SUMDB_UPSTREAM` | `https://sum.golang.org` | Checksum database |
| `MUTABLE_TTL` | `300` | Seconds to cache `@v/list` and `@latest` |
| `CACHE_DIR` / `DB_PATH` | `./data/cache` / `./data/gohub.db` | Storage |
| `ADMIN_TOKEN` | empty | Enables the purge API |

## API
| Endpoint | Purpose |
|---|---|
| `GET /api/stats` | Counters and disk usage |
| `GET /api/modules?q=` | Search cached modules |
| `POST /api/prefetch` | Body is a `go.sum`; downloads its modules in the background |
| `DELETE /api/cache/<module>` | Purge one module (`Authorization: Bearer <token>`) |
| `GET /healthz` | Health check |

## Private modules
Keep them out of the proxy: `go env -w GOPRIVATE=git.example.com/*`.

## Development
`pip install -r requirements-dev.txt && ruff check . && pytest`. CI (`.github/workflows/ci.yml`) runs lint and tests on Support Python 3.11 to 3.13
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for diagrams.


## 👤 Author
        
[Hadi Cahyadi](mailto:cumulus13@gmail.com)
    

[![Buy Me a Coffee](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/cumulus13)

[![Donate via Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/cumulus13)
 
[Support me on Patreon](https://www.patreon.com/cumulus13)