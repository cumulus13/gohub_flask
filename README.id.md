# gohub_flask

**Go module proxy** dengan cache (protokol GOPROXY) berbasis Flask, sejenis pypihub, gemhub, dan composerhub_flask.
Bahasa: [English](README.md) · **Bahasa Indonesia**

<p align="center">
  <a href="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" target="_blank">
    <img src="https://raw.githubusercontent.com/cumulus13/gohub_flask/refs/heads/master/images/logo.png" width="60%" alt="logo">
  </a>
</p>

## Mengapa
`go mod download` menghubungi `proxy.golang.org` setiap build bersih. Di jaringan lambat atau tidak stabil muncul error seperti
`net/http: TLS handshake timeout`. gohub menyimpan semua modul di disk sendiri, sehingga build berikutnya tidak perlu keluar jaringan lokal.

## Fitur
- Protokol GOPROXY lengkap: `@v/list`, `@latest`, `.info`, `.mod`, `.zip`
- Proxy checksum database (`/sumdb/sum.golang.org/`), jadi `GONOSUMDB` tidak diperlukan
- Banyak upstream dengan fallback otomatis (bawaan: proxy.golang.org, lalu goproxy.io)
- Tetap melayani data lama bila semua upstream mati; unduhan atomik; satu unduhan per modul walau diakses bersamaan
- Web UI modern: statistik, pencarian modul, perintah setup siap salin, pemanasan cache dari `go.sum`
- API purge untuk admin dengan bearer token

## Mulai cepat
```bash
docker compose up -d --build       # UI di http://localhost:8080
go env -w GOPROXY=http://localhost:8080,direct
go mod download                    # pertama: MISS, berikutnya: HIT
```
Tanpa Docker: `pip install -r requirements.txt && python app.py`.

## Solusi error build Docker
Teruskan proxy ke proses build agar `go mod download` memakai cache dan kembali ke internet bila gagal:
```dockerfile
FROM golang:1.22-alpine AS build
ARG GOPROXY=https://proxy.golang.org,direct
ENV GOPROXY=$GOPROXY
RUN go mod download
```
```yaml
# docker-compose.yml proyek kamu
build:
  args:
    GOPROXY: http://host.docker.internal:8080,https://proxy.golang.org,direct
  # di Linux tambahkan: extra_hosts: ["host.docker.internal:host-gateway"]
```
Go menerima `http://` biasa untuk proxy; `GOINSECURE` tidak diperlukan.

## Konfigurasi
| Variabel | Bawaan | Arti |
|---|---|---|
| `UPSTREAMS` | `https://proxy.golang.org,https://goproxy.io` | Upstream, dicoba berurutan |
| `SUMDB_UPSTREAM` | `https://sum.golang.org` | Checksum database |
| `MUTABLE_TTL` | `300` | Detik cache untuk `@v/list` dan `@latest` |
| `CACHE_DIR` / `DB_PATH` | `./data/cache` / `./data/gohub.db` | Penyimpanan |
| `ADMIN_TOKEN` | kosong | Mengaktifkan API purge |

## API
| Endpoint | Fungsi |
|---|---|
| `GET /api/stats` | Penghitung dan pemakaian disk |
| `GET /api/modules?q=` | Cari modul di cache |
| `POST /api/prefetch` | Body berisi `go.sum`; modulnya diunduh di latar belakang |
| `DELETE /api/cache/<module>` | Hapus satu modul (`Authorization: Bearer <token>`) |
| `GET /healthz` | Cek kesehatan |

## Modul privat
Jangan lewatkan proxy: `go env -w GOPRIVATE=git.example.com/*`.

## Pengembangan
`pip install -r requirements-dev.txt && ruff check . && pytest`. CI (`.github/workflows/ci.yml`) menjalankan lint dan test di Python 3.11 sampai 3.13
Diagram ada di [docs/ARCHITECTURE.id.md](docs/ARCHITECTURE.id.md).
