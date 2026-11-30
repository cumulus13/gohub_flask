# Arsitektur
[English](ARCHITECTURE.md)

## Gambaran umum
```mermaid
flowchart LR
  Dev[go build / go mod download] -->|GOPROXY| Hub[gohub Flask + gunicorn]
  CI[CI runner / build Docker] -->|GOPROXY| Hub
  Hub --> Disk[(Cache disk)]
  Hub --> DB[(SQLite statistik)]
  Hub -->|miss| U1[proxy.golang.org]
  Hub -.->|fallback| U2[goproxy.io]
  Hub -->|sumdb| S[sum.golang.org]
  UI[Web UI] --> Hub
```

## Alur permintaan
```mermaid
sequenceDiagram
  participant C as perintah go
  participant H as gohub
  participant D as Disk
  participant U as Upstream
  C->>H: GET /mod/@v/v1.2.3.zip
  H->>D: ada?
  alt HIT
    D-->>H: file
  else MISS
    H->>U: coba upstream 1, lalu 2
    U-->>H: 200 stream
    H->>D: tulis file sementara, rename atomik
  end
  H-->>C: zip + X-Gohub-Cache
```

## Kebijakan cache
```mermaid
flowchart TD
  R[Permintaan] --> K{Jenis}
  K -->|.info .mod .zip| I[Immutable: simpan selamanya]
  K -->|@v/list, @latest| M{Lebih tua dari MUTABLE_TTL?}
  M -->|belum| Serve[Layani dari cache]
  M -->|sudah| Re[Ambil ulang]
  Re -->|upstream mati| Stale[Layani salinan lama]
  Re -->|ok| Serve
```

## Model data
```mermaid
erDiagram
  ENTRIES { text rel PK  text module  text version  text kind  int size  int hits  real cached_at  real last_hit }
  COUNTERS { text name PK  int value }
```
Path modul disimpan dengan huruf besar ter-encode di disk (`!burnt!sushi`) sesuai protokol Go, lalu di-decode untuk tampilan.

## 👤 Author
        
[Hadi Cahyadi](mailto:cumulus13@gmail.com)
    

[![Buy Me a Coffee](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/cumulus13)

[![Donate via Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/cumulus13)
 
[Support me on Patreon](https://www.patreon.com/cumulus13)