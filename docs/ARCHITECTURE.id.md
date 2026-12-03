# Arsitektur
[English](ARCHITECTURE.md)

## Gambaran umum
```mermaid
flowchart LR
  Dev[go build / go mod download] -->|GOPROXY| Hub[gohub Flask + gunicorn]
  CI[CI / Docker builds] -->|GOPROXY| Hub
  UI[Web UI: index + /project/module] --> Hub
  Hub --> Disk[(Cache disk)]
  Hub --> SQL[(SQLite or PostgreSQL)]
  Hub <-->|optional| Redis[(Redis)]
  Hub -->|miss| U1[proxy.golang.org]
  Hub -.->|fallback| U2[goproxy.io]
  Hub -->|sumdb| S[sum.golang.org]
```

## Alur permintaan
```mermaid
sequenceDiagram
  participant C as perintah go
  participant H as gohub
  participant R as Redis
  participant D as Cache disk
  participant U as Upstreams
  C->>H: GET /mod/@v/v1.2.3.mod
  H->>R: GET object
  alt Redis HIT
    R-->>H: bytes
  else Redis miss or disabled
    H->>D: exists?
    alt disk HIT
      D-->>H: file
    else MISS
      H->>U: upstream 1, then 2
      U-->>H: 200 stream
      H->>D: temp file + atomic rename
    end
    H->>R: SETEX (small objects only)
  end
  H->>R: HINCRBY counters
  H-->>C: response + X-Gohub-Cache
```

## Lapisan cache dan kebijakan
```mermaid
flowchart TD
  Req[Request] --> K{Kind}
  K -->|.zip| Z[Disk only]
  K -->|.info .mod| I[Immutable: simpan on disk + Redis REDIS_TTL]
  K -->|@v/list, @latest| M{Older than MUTABLE_TTL?}
  M -->|no| Serve[Serve cache]
  M -->|yes| Re[Refetch upstream]
  Re -->|upstream down| Stale[Serve stale copy]
  Re -->|ok| Serve
```

## Model data
```mermaid
erDiagram
  ENTRIES { text rel PK  text module  text version  text kind  bigint size  bigint hits  float cached_at  float last_hit }
  COUNTERS { text name PK  bigint value }
```
Path modul disimpan dengan huruf besar ter-encode di disk (`!burnt!sushi`) sesuai protokol Go, lalu di-decode untuk tampilan. Penghitung di-buffer di Redis dan di-flush ke database SQL setiap `FLUSH_INTERVAL` detik serta pada setiap panggilan `/api/stats`.

## Kontrol akses
```mermaid
flowchart TD
  R[Permintaan masuk] --> P{Jalur proxy?}
  P -->|ya| N{Prefiks /t/token/ valid atau alamat klien di ALLOWED_NETS atau Basic auth (AUTH_SCOPE=all)?}
  N -->|ya| S[Layani]
  N -->|tidak| F[403 atau 401, alamat dicatat]
  P -->|tidak| U[Web UI dan /api: Basic auth bila AUTH_USERS diset]
  U --> S
```

## 👤 Author
        
[Hadi Cahyadi](mailto:cumulus13@gmail.com)
    

[![Buy Me a Coffee](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/cumulus13)

[![Donate via Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/cumulus13)
 
[Support me on Patreon](https://www.patreon.com/cumulus13)
