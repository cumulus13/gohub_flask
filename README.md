# gohub_flask

A caching **Go module proxy** (GOPROXY protocol) built with Flask, in the spirit of pypihub, gemhub and composerhub_flask.


<p align="center">
  <a href="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" target="_blank">
    <img src="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" width="60%" alt="logo">
  </a>
</p>


Language: **English** · [Bahasa Indonesia](README.id.md)

## Why
`go mod download` talks to `proxy.golang.org` on every clean build. On slow or flaky networks this fails with errors such as `net/http: TLS handshake timeout`. gohub keeps every module on your own disk, so the second build never leaves your LAN.

## Features
- Full GOPROXY protocol: `@v/list`, `@latest`, `.info`, `.mod`, `.zip`, and revision queries such as `go get mod@master` or `@<commit>`
- Checksum database proxy (`/sumdb/sum.golang.org/`), so `GONOSUMDB` is not needed
- Several upstreams with automatic fallback (proxy.golang.org, then goproxy.io); stale data is served when every upstream is down; atomic downloads; one download per module even under load
- Storage: **SQLite** (default) or **PostgreSQL** (`DATABASE_URL`); optional **Redis** (`REDIS_URL`) as a shared cache, counter buffer and API cache. If Redis is down gohub keeps working
- **Web UI** (design shared with PyPihub, Bootstrap, self-hosted fonts, light/dark theme, strict CSP, no CDN):
  - module list with live search (press `/`), sortable columns, pagination and a ready-to-copy `go get` command
  - module page `/project/<module>` and `/project/<module>@<version>`: README (Markdown rendered by a built-in safe renderer, relative links and images resolved against the GitHub repository) from the cached source archive, licence, `go` directive, dependencies (linked when cached), packages, release history with dates, download files, per-day download chart
- Access control: Basic auth for the UI and `/api`, optional source-address allow-list for the proxy paths (see *Security*)
- Cache warm-up from a `go.sum` / `go.mod`, admin purge API, `/healthz`

## Quick start
```bash
docker compose up -d --build       # UI at http://localhost:8080 (with PostgreSQL and Redis)
go env -w GOPROXY=http://localhost:8080,direct
go mod download                    # first run: MISS, next runs: HIT
```
Without Docker: `pip install -r requirements.txt && python app.py` (SQLite, no Redis, port 5004). Copy `.env.example` to `.env` and install the optional `envdot` package to load it automatically.

## Docker build
```dockerfile
FROM golang:1.22-alpine AS build
ARG GOPROXY=http://host.docker.internal:8080,https://proxy.golang.org,direct
ENV GOPROXY=$GOPROXY
RUN go mod download
```
On Linux add `extra_hosts: ["host.docker.internal:host-gateway"]` to the service, or use the LAN address of the server. Go accepts plain `http://` for a proxy.

## Security
**Do not put a username and password in GOPROXY over plain http.** The go command refuses it: `go: ...: refusing to pass credentials to insecure URL: http://user:pass@host/...`. It would also leave the password in the image history (`ARG`). Instead:
- **`ALLOWED_NETS`** (plain-http LAN): `ALLOWED_NETS=222.222.222.0/24,172.16.0.0/12` (`private` = 10/8, 172.16/12, 192.168/16, loopback). **Docker builds do not come from your LAN address**: the container reaches gohub through the Docker bridge network (usually `172.16.0.0/12`), so include it. Every denied request is logged with the address gohub saw (`proxy access DENIED for 172.18.0.1`) and the 403 body names it. Behind a reverse proxy set `TRUST_PROXY=1`.
- **`PROXY_TOKENS`** (works from anywhere, no address list): `PROXY_TOKENS=<long-random>` and clients use `GOPROXY=http://host:5004/t/<long-random>,direct`. The token is a path prefix, which the go command accepts over http (unlike credentials). Keep it out of public repositories; for a Docker build prefer a build arg over a hard-coded value.
- Any configured mechanism grants access; with none configured the proxy paths are open.
- **https** (Caddy, nginx, Traefik) plus `AUTH_SCOPE=all`: then `GOPROXY=https://user:pass@host` works, and the proxy paths need the password.
- `AUTH_USERS=user:pass;user2:pass2` always protects the web UI and `/api` (default `AUTH_SCOPE=ui`). `/healthz` and `/static/` stay open.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAMS` | `https://proxy.golang.org,https://goproxy.io` | Upstream proxies, tried in order |
| `SUMDB_UPSTREAM` | `https://sum.golang.org` | Checksum database |
| `MUTABLE_TTL` | `300` | Seconds to cache `@v/list`, `@latest` and branch/commit queries |
| `CACHE_DIR` | `./data/cache` | Where module files are stored |
| `DATABASE_URL` | empty | `postgresql://user:pass@host:5432/db`; empty uses SQLite at `DB_PATH` |
| `DB_PATH` | `./data/gohub.db` | SQLite file (WAL mode) |
| `REDIS_URL` | empty | `redis://host:6379/0`; empty disables Redis |
| `REDIS_TTL` / `REDIS_MAX_OBJECT` | `86400` / `1048576` | TTL and max size (bytes) of immutable objects in Redis; `.zip` never goes to Redis |
| `API_CACHE_TTL` / `FLUSH_INTERVAL` | `5` / `30` | Seconds to cache `/api/*` / to flush Redis counters into SQL |
| `ADMIN_TOKEN` | empty | Enables the purge API |
| `AUTH_USERS` / `AUTH_SCOPE` | empty / `ui` | Basic auth, see *Security* |
| `PROXY_TOKENS` | empty | Secrets for `/t/<token>/` URLs, see *Security* |
| `DB_POOL_MAX` | `10` | PostgreSQL connection pool size |
| `ALLOWED_NETS` / `TRUST_PROXY` | empty / `0` | Source-address allow-list for proxy paths / trust `X-Forwarded-For` |
| `UI_PER_PAGE` | `30` | Modules per page (10 to 100) |
| `PORT` | `5004` | Port for `python app.py` (Docker uses 8080) |

## API
| Endpoint | Purpose |
|---|---|
| `GET /api/stats` | Counters and disk usage |
| `GET /api/modules?q=` | Search cached modules |
| `GET /api/module/<module>[@version]` | JSON detail of one module |
| `POST /api/prefetch` | Body is a `go.sum` or `go.mod`; downloads in the background |
| `DELETE /api/cache/<module>` | Purge one module (`Authorization: Bearer <token>`) |
| `GET /healthz` | Health check (503 when the cache directory or database fails) |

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
