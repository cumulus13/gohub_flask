# Architecture
[Bahasa Indonesia](ARCHITECTURE.id.md)

## Overview
```mermaid
flowchart LR
  Dev[go build / go mod download] -->|GOPROXY| Hub[gohub Flask + gunicorn]
  CI[CI runners / Docker builds] -->|GOPROXY| Hub
  Hub --> Disk[(Disk cache)]
  Hub --> DB[(SQLite stats)]
  Hub -->|miss| U1[proxy.golang.org]
  Hub -.->|fallback| U2[goproxy.io]
  Hub -->|sumdb| S[sum.golang.org]
  UI[Web UI] --> Hub
```

## Request flow
```mermaid
sequenceDiagram
  participant C as go command
  participant H as gohub
  participant D as Disk
  participant U as Upstreams
  C->>H: GET /mod/@v/v1.2.3.zip
  H->>D: exists?
  alt HIT
    D-->>H: file
  else MISS
    H->>U: try upstream 1, then 2
    U-->>H: 200 stream
    H->>D: write temp file, atomic rename
  end
  H-->>C: zip + X-Gohub-Cache
```

## Cache policy
```mermaid
flowchart TD
  R[Request] --> K{Kind}
  K -->|.info .mod .zip| I[Immutable: cache forever]
  K -->|@v/list, @latest| M{Older than MUTABLE_TTL?}
  M -->|no| Serve[Serve cache]
  M -->|yes| Re[Refetch]
  Re -->|upstream down| Stale[Serve stale copy]
  Re -->|ok| Serve
```

## Data model
```mermaid
erDiagram
  ENTRIES { text rel PK  text module  text version  text kind  int size  int hits  real cached_at  real last_hit }
  COUNTERS { text name PK  int value }
```
Module paths are stored case-encoded on disk (`!burnt!sushi`), as the Go protocol requires, and decoded for display.

## 👤 Author
        
[Hadi Cahyadi](mailto:cumulus13@gmail.com)
    

[![Buy Me a Coffee](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/cumulus13)

[![Donate via Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/cumulus13)
 
[Support me on Patreon](https://www.patreon.com/cumulus13)