# gohub_flask

**Go module proxy** dengan cache (protokol GOPROXY) berbasis Flask, sejenis pypihub, gemhub, dan composerhub_flask.
Bahasa: [English](README.md) · **Bahasa Indonesia**

<p align="center">
  <a href="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" target="_blank">
    <img src="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" width="60%" alt="logo">
  </a>
</p>

## Mengapa
`go mod download` menghubungi `proxy.golang.org` setiap build bersih. Di jaringan lambat atau tidak stabil muncul error seperti `net/http: TLS handshake timeout`. gohub menyimpan semua modul di disk sendiri, sehingga build berikutnya tidak perlu keluar jaringan lokal.

## Fitur
- Protokol GOPROXY lengkap: `@v/list`, `@latest`, `.info`, `.mod`, `.zip`, dan query revisi seperti `go get mod@master` atau `@<commit>`
- Proxy checksum database (`/sumdb/sum.golang.org/`), jadi `GONOSUMDB` tidak diperlukan
- Beberapa upstream dengan fallback otomatis (proxy.golang.org, lalu goproxy.io); data lama tetap dilayani bila semua upstream mati; unduhan atomik; satu unduhan per modul walau diakses bersamaan
- Penyimpanan: **SQLite** (bawaan) atau **PostgreSQL** (`DATABASE_URL`); **Redis** opsional (`REDIS_URL`) sebagai cache bersama, buffer penghitung, dan cache API. Bila Redis mati gohub tetap jalan
- **Web UI** (desain sama dengan PyPihub, Bootstrap, font self-hosted, tema terang/gelap, CSP ketat, tanpa CDN):
  - daftar modul dengan pencarian langsung (tekan `/`), kolom yang bisa diurutkan, paginasi, dan perintah `go get` siap salin
  - halaman modul `/project/<module>` dan `/project/<module>@<version>`: README (Markdown dirender renderer bawaan yang aman, link dan gambar relatif diarahkan ke repositori GitHub) dari arsip source yang ter-cache, lisensi, direktif `go`, dependensi (bertaut bila ada di cache), package, riwayat rilis dengan tanggal, file unduhan, dan grafik unduhan per hari
- Kontrol akses: Basic auth untuk UI dan `/api`, daftar alamat sumber yang diizinkan untuk jalur proxy (lihat *Keamanan*)
- Pemanasan cache dari `go.sum` / `go.mod`, API purge untuk admin, `/healthz`

## Mulai cepat
```bash
docker compose up -d --build       # UI di http://localhost:8080 (bersama PostgreSQL dan Redis)
go env -w GOPROXY=http://localhost:8080,direct
go mod download                    # pertama: MISS, berikutnya: HIT
```
Tanpa Docker: `pip install -r requirements.txt && python app.py` (SQLite, tanpa Redis, port 5004). Salin `.env.example` ke `.env` dan pasang paket opsional `envdot` agar dimuat otomatis.

## Build Docker
```dockerfile
FROM golang:1.22-alpine AS build
ARG GOPROXY=http://host.docker.internal:8080,https://proxy.golang.org,direct
ENV GOPROXY=$GOPROXY
RUN go mod download
```
Di Linux tambahkan `extra_hosts: ["host.docker.internal:host-gateway"]` pada service, atau pakai alamat LAN server. Go menerima `http://` biasa untuk proxy.

## Keamanan
**Jangan menaruh username dan password di GOPROXY lewat http biasa.** Perintah go menolaknya: `go: ...: refusing to pass credentials to insecure URL: http://user:pass@host/...`. Password juga akan tersimpan di riwayat image (`ARG`). Gunakan salah satu cara berikut:
- **`ALLOWED_NETS`** (LAN http): `ALLOWED_NETS=222.222.222.0/24,172.16.0.0/12` (`private` = 10/8, 172.16/12, 192.168/16, loopback). **Build Docker tidak datang dari alamat LAN kamu**: container mengakses gohub lewat jaringan bridge Docker (biasanya `172.16.0.0/12`), jadi sertakan rentang itu. Setiap permintaan yang ditolak dicatat di log beserta alamat yang dilihat gohub (`proxy access DENIED for 172.18.0.1`) dan body 403 menyebutkannya. Di belakang reverse proxy set `TRUST_PROXY=1`.
- **`PROXY_TOKENS`** (jalan dari mana saja, tanpa daftar alamat): `PROXY_TOKENS=<acak-panjang>` dan klien memakai `GOPROXY=http://host:5004/t/<acak-panjang>,direct`. Token berupa prefiks path, yang diterima perintah go lewat http (berbeda dengan kredensial). Jangan taruh di repositori publik; untuk build Docker lebih baik lewat build arg daripada ditulis langsung.
- Mekanisme apa pun yang diset akan memberi akses; bila tidak ada yang diset, jalur proxy terbuka.
- **https** (Caddy, nginx, Traefik) plus `AUTH_SCOPE=all`: maka `GOPROXY=https://user:pass@host` berfungsi, dan jalur proxy memerlukan password.
- `AUTH_USERS=user:pass;user2:pass2` selalu melindungi web UI dan `/api` (bawaan `AUTH_SCOPE=ui`). `/healthz` dan `/static/` tetap terbuka.

## Konfigurasi
| Variabel | Bawaan | Arti |
|---|---|---|
| `UPSTREAMS` | `https://proxy.golang.org,https://goproxy.io` | Upstream, dicoba berurutan |
| `SUMDB_UPSTREAM` | `https://sum.golang.org` | Checksum database |
| `MUTABLE_TTL` | `300` | Detik cache untuk `@v/list`, `@latest`, dan query branch/commit |
| `CACHE_DIR` | `./data/cache` | Lokasi file modul |
| `DATABASE_URL` | kosong | `postgresql://user:pass@host:5432/db`; kosong memakai SQLite di `DB_PATH` |
| `DB_PATH` | `./data/gohub.db` | File SQLite (mode WAL) |
| `REDIS_URL` | kosong | `redis://host:6379/0`; kosong menonaktifkan Redis |
| `REDIS_TTL` / `REDIS_MAX_OBJECT` | `86400` / `1048576` | TTL dan ukuran maks (byte) objek immutable di Redis; `.zip` tidak pernah masuk Redis |
| `API_CACHE_TTL` / `FLUSH_INTERVAL` | `5` / `30` | Detik cache `/api/*` / flush penghitung Redis ke SQL |
| `ADMIN_TOKEN` | kosong | Mengaktifkan API purge |
| `AUTH_USERS` / `AUTH_SCOPE` | kosong / `ui` | Basic auth, lihat *Keamanan* |
| `PROXY_TOKENS` | kosong | Rahasia untuk URL `/t/<token>/`, lihat *Keamanan* |
| `DB_POOL_MAX` | `10` | Ukuran pool koneksi PostgreSQL |
| `ALLOWED_NETS` / `TRUST_PROXY` | kosong / `0` | Daftar alamat sumber untuk jalur proxy / percaya `X-Forwarded-For` |
| `UI_PER_PAGE` | `30` | Modul per halaman (10 sampai 100) |
| `PORT` | `5004` | Port untuk `python app.py` (Docker memakai 8080) |

## API
| Endpoint | Fungsi |
|---|---|
| `GET /api/stats` | Penghitung dan pemakaian disk |
| `GET /api/modules?q=` | Cari modul di cache |
| `GET /api/module/<module>[@version]` | Detail JSON satu modul |
| `POST /api/prefetch` | Body berisi `go.sum` atau `go.mod`; diunduh di latar belakang |
| `DELETE /api/cache/<module>` | Hapus satu modul (`Authorization: Bearer <token>`) |
| `GET /healthz` | Cek kesehatan (503 bila direktori cache atau database bermasalah) |

## Modul privat
Jangan lewatkan proxy: `go env -w GOPRIVATE=git.example.com/*`.

## Pengembangan
`pip install -r requirements-dev.txt && ruff check . && pytest`. CI (`.github/workflows/ci.yml`) menjalankan lint dan test di Python 3.11 sampai 3.13
Diagram ada di [docs/ARCHITECTURE.id.md](docs/ARCHITECTURE.id.md).
