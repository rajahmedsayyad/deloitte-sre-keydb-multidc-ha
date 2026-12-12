# Backup and Disaster Recovery Design

> **Cloud Boundary:** Sections 1–2 cover KeyDB persistence and procedures validated locally in Phase 6 (`evidence/phase6-backup-restore.md`). Section 3 (AWS S3 off-site architecture) is **proposed for production cloud / documentation only** — no AWS resources were created.

---

## 1. KeyDB Persistence Strategy (RDB + AOF Hybrid)

Configured in [config/keydb.conf](../config/keydb.conf) (`Implemented and tested locally`):
- **RDB Snapshots (`save 900 1`, `save 300 10`, `save 60 10000`, `rdbchecksum yes`, `rdbcompression yes`):** Compact point-in-time binary snapshots ideal for fast cold boots and off-site archival.
- **Append-Only File (`appendonly yes`, `appendfsync everysec`, `aof-use-rdb-preamble yes`):** Logs every write command; `everysec` bounds local disk persistence flush loss on crash to ~1s without paying per-write `fsync` latency; `aof-use-rdb-preamble yes` rewrites the AOF base as a compact RDB header for faster startup.
- **`no-appendfsync-on-rewrite yes`:** Prevents AOF `fsync()` stalls on the write thread while `BGSAVE` or `BGREWRITEAOF` performs heavy sequential disk I/O.
- **Production Snapshot Offloading Rule:** In production (`50 GB/node`), trigger scheduled `BGSAVE` backups on **replicas (e.g., DC2 Tier-1/Tier-2)** rather than active DC1 primaries whenever possible so `fork()` Copy-on-Write overhead does not impact primary write P99 latency.

---

## 2. Backup Frequency, Retention, Integrity Checks & Local Recovery SOP

### Proposed Schedule & Retention (Production Target)
- **Hourly Incremental / AOF Checkpoints:** Local EBS/NVMe + hourly RDB snapshots per shard (`24 hours` local + S3 Standard).
- **Daily Snapshots:** Retained `30 days` (S3 Standard -> S3 Standard-IA after 7 days).
- **Weekly / Monthly Compliance Snapshots:** Retained `90–365 days` (S3 Glacier Instant Retrieval / Object Lock where mandated).

### Mandatory Integrity Checks (Validated in `evidence/phase6-backup-restore.md`)
1. Confirm `BGSAVE` completed cleanly (`rdb_bgsave_in_progress == 0`, `rdb_last_bgsave_status == ok`, `rdb_last_save_time` advanced).
2. Generate SHA-256 checksum of `dump.rdb`.
3. Validate binary RDB integrity with `keydb-check-rdb` (exit code `0`, `Checksum OK`).
4. **Restore Drill:** Periodically restore `dump.rdb` into an **isolated** instance (`--network none` / isolated VPC subnet), verify `DBSIZE` and sample key digests, and record restore duration.

### Local Recovery Procedure (From Verified RDB)
1. Never overwrite live volumes during validation; test restore first in an isolated instance (`--appendonly no`).
2. For full cluster recovery from backup: stop client writes at HAProxy -> replace `/data/dump.rdb` (and disable/regenerate AOF if restoring strictly to RDB point-in-time so stale AOF does not override RDB!) -> start single authoritative primary -> verify `DBSIZE` & keys -> attach replicas via `scripts/resync_restored.py` -> verify `validate_post_failover.py --write-test`.

---

## 3. Proposed Production Off-Site Backup Architecture (AWS S3 — Documentation Only)

**Status: Proposed for production cloud / Not implemented / Not tested.**

```text
DC1 / DC2 KeyDB Replica (BGSAVE -> /data/dump.rdb + SHA-256 manifest)
        │  (Private VPC Gateway Endpoint for S3 — zero internet traversal)
        ▼
Primary Backup Bucket: s3://prod-keydb-backups-ap-south-1 (SSE-KMS CMK + Versioning + Object Lock)
        │  (S3 Cross-Region Replication [CRR] — async)
        ▼
DR Backup Bucket:      s3://prod-keydb-backups-ap-south-2 (Separate KMS Key + Separate Region)
```

- **Encryption:** Server-Side Encryption with AWS KMS Customer Managed Keys (`SSE-KMS`), TLS-only bucket policy (`aws:SecureTransport: true`), Block Public Access enabled on all accounts/buckets.
- **IAM Least Privilege:**
  - Backup agent role on KeyDB instances: `s3:PutObject` (only on `backups/<shard>/<date>/*`) and `kms:GenerateDataKey`; **deny `s3:DeleteObject` / `s3:BypassGovernanceRetention`**.
  - Restore operator/automation role (separate): `s3:GetObject`, `kms:Decrypt`, restricted by MFA/SSM approval gate.
- **Lifecycle & Protection Policies:**
  - Versioning enabled + **S3 Object Lock (Governance/Compliance mode)** for ransomware/accidental deletion protection (since replication alone propagates an accidental `FLUSHALL`!).
  - Lifecycle: Standard (`0–14d`) -> Standard-IA (`14–60d`) -> Glacier Instant Retrieval (`60–365d`) -> Expire (`365d+`).
- **Cross-Region Protection:** S3 CRR asynchronously copies encrypted RDB + SHA-256 manifests from `ap-south-1` to `ap-south-2` (DR region) so backups survive a complete primary-region outage.
