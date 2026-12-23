# Ingestion V1 — Architecture

**Bench checkpoint: 23 December 2026.** English labels; continuous ingestion
and service startup validated on Noctua. Not a field deployment or endurance
qualification. See [measurements and limitations](ingestion-v1.md).

[Zoomable SVG overview](ingestion-architecture.svg)

## 1. Complete module and data flow

```mermaid
flowchart TD
    U["Umbra — native event recording"]
    FTP["vsftpd — FTPS receiver"]
    FILES["Incoming originals — MP4 candidate files"]
    LOGS["Active and numbered FTPS logs"]
    SVC["systemd — concurrent_cli; instance lock; SQLite WAL"]
    CO["concurrent_coordinator — regular log cycles, readiness and reports"]
    subgraph MAIN["Main thread — log ingestion"]
      SC["log_scanner / log_reader / log_parser"]
      LC["log_cycle — report source health"]
      TS["transfer_manager / transfer_store — bounded event correlation"]
      EXP["transfer_expiry — monotonic observation"]
      READY{"All discovered sources readable and cursor caught up?"}
    end
    DB[("SQLite — log sources, raw events, checkpoints; transfer attempts, cursor and unmatched outcomes; qualification history")]
    subgraph WORKER["Independent qualification_worker — own SQLite connection"]
      W["Latest readiness request; reset on lost readiness"]
      I["qualification_engine"]
      E["transfer_evidence — read-only consistent index"]
      F["file_resolver / file_snapshot / file_stability"]
      SIZE["file_size_check / qualification_policy"]
      G["qualification_cache / qualification_retry — exact context, cooldown and holds"]
      RUN["qualification_runner — FFprobe; selective FFmpeg"]
      Q["qualification_store — append completed result"]
      REP["Bounded FIFO reports"]
    end
    OFF["Explicit operator-confirmed offline recovery — qualification_recovery; separate cache"]
    U --> FTP
    FTP --> FILES
    FTP --> LOGS
    SVC --> CO
    CO --> LC
    LOGS --> SC
    LC --> SC
    SC -->|"events + checkpoints"| DB
    LC --> TS
    DB --> TS
    TS -->|"attempts + processing cursor"| DB
    TS --> EXP
    EXP --> DB
    LC --> READY
    TS --> READY
    READY -->|yes or no| W
    CO --> W
    W --> I
    DB --> E
    FILES --> F
    I --> E
    I --> F
    E --> SIZE
    F --> SIZE
    SIZE --> G
    DB --> G
    G -->|new eligible job| RUN
    G -->|cache hit or hold| REP
    RUN --> Q
    Q --> DB
    Q --> REP
    REP --> CO
    OFF -. explicit separate invocation .-> I
```

The original media files are inspected read-only. Scanner work is not itself
bounded by the transfer batch limit. One worker runs at a time; requests are
coalesced, completed reports are queued in order (capacity 64, overflow is an
error). A readiness loss resets subsequent observations; it cannot instantly
cancel an already-running FFmpeg job. The offline recovery path is not a
continuous-service feature and must not run against the same DB concurrently.

## 2. Qualification decision tree

```mermaid
flowchart TD
    A["Qualification cycle requested"] --> B{"Fresh logs ready and transfer index caught up?"}
    B -->|no| BLOCK["Block cycle; reset observation tracker"]
    B -->|yes| C{"Regular MP4 candidate, inspected and stable?"}
    C -->|no| WAIT["Skip or wait; preserve original"]
    C -->|yes| D{"FTP transfer evidence"}
    D -->|IN_PROGRESS| WAIT
    D -->|SUCCESS or FAILED in online mode| P
    D -->|NO_LOG or UNKNOWN| E{"Explicit offline recovery mode confirmed?"}
    E -->|no| HOLD["Unconfirmed — do not auto-qualify"]
    E -->|yes| P
    D -->|AMBIGUOUS| HOLD
    D -->|SUCCESS or FAILED in recovery mode| SKIP["Skip in recovery mode"]
    P{"Nonempty snapshot and valid inspection context?"}
    P -->|no| REVIEW["Policy REVIEW or WAIT; do not start media job"]
    P -->|yes| S{"SUCCESS and exact byte match and not selected for deep sampling?"}
    S -->|yes| PROBE["PROBE"]
    S -->|no| DEEP["PROBE_AND_DECODE"]
    PROBE --> K{"Exact matching positive cache record?"}
    DEEP --> K
    K -->|yes| REUSE["Reuse — no new qualification"]
    K -->|no| R{"Retry/review gate and work budget permit?"}
    R -->|no| DEFER["Hold or defer; no new media job"]
    R -->|yes| RUN["Read-only qualification: probe and optional full video decode; verify identity"]
    RUN --> OUT["Append result and evidence references — METADATA_OK, DECODE_OK, RETRY or REVIEW (WAIT possible)"]
```

The policy supports optional deep quality sampling; the automatic engine does
not currently select successful transfers for sampling. Policy WAIT/REVIEW
plans that do not start a media job are counted as waiting by the current
engine rather than always producing a history row. Technical decodability is
not evidence of successful FTP delivery or original clip completeness.

## 3. Recording-to-qualification sequence

```mermaid
sequenceDiagram
    participant U as Umbra
    participant F as vsftpd
    participant M as Incoming MP4
    participant L as Main log cycle
    participant D as SQLite WAL
    participant C as Coordinator
    participant W as Qualification worker
    U->>F: STOR and encrypted FTPS data
    F->>M: Write original video
    F-->>L: Log STOR, responses, terminal upload outcome
    L->>D: Persist raw events and checkpoints
    L->>D: Correlate bounded batches; commit cursor
    L-->>C: Readiness report (false if gap/backlog)
    C-->>W: Submit latest readiness
    W->>D: Read consistent transfer evidence
    W->>M: Inspect snapshot, observe stability and size
    alt Still transferring or evidence not ready
        W-->>C: Wait or block; no media job
    else Eligible and stable
        W->>D: Check qualification cache and retry holds
        alt Exact cached result
            W-->>C: Cache hit
        else New eligible job
            par Qualification worker
                W->>M: FFprobe and optional deep FFmpeg decode
                W->>D: Append result with fingerprint and evidence
            and Independent main thread
                L->>D: Continue log scanning and transfer correlation
            end
            W-->>C: Completed report via FIFO
        end
    end
```

## Boundary of current validation

Live FTPS acquisition and qualification, concurrent decoding, controlled
restart, an idle SIGKILL and automatic boot startup have been demonstrated.
Outstanding: active-work crash/physical power loss, actual service log
rotation and inaccessible-source policy, historical pending resolution,
retry/overwrite reconciliation and operator reset, durable recording index
and retention, dedicated service account, storage migration, 72-hour endurance,
animal-event detection, energy sizing and field deployment.
