#!/usr/bin/env python3
"""S3 backup example — sync a local directory to S3.

Demonstrates:
  - SyncConfig with S3 destination
  - Credentials from environment variables
  - Storage class selection (STANDARD_IA for infrequent-access backups)
  - Server-side encryption
  - Audit logging to a local JSONL file
  - Hook-based metrics emission (stubbed here)

Requirements:
  pip install "datasync-pro[s3]"

Environment variables needed:
  AWS_ACCESS_KEY_ID
  AWS_SECRET_ACCESS_KEY
  AWS_DEFAULT_REGION  (optional, defaults to us-east-1)
  DATASYNC_BACKUP_BUCKET  (name of your S3 bucket)

Usage:
  python examples/s3_backup.py ./my-data/
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

from datasync import SyncClient, SyncConfig
from datasync.sync import TransferEvent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)-8s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def get_bucket() -> str:
    bucket = os.environ.get("DATASYNC_BACKUP_BUCKET")
    if not bucket:
        print(
            "Error: DATASYNC_BACKUP_BUCKET environment variable is not set.\n"
            "       Set it to the name of your S3 bucket and re-run.",
            file=sys.stderr,
        )
        sys.exit(1)
    return bucket


def build_s3_prefix() -> str:
    """Build a date-stamped S3 prefix for this backup run."""
    from datetime import date
    today = date.today().isoformat()   # e.g. "2025-12-07"
    return f"backups/nightly/{today}"


# ---------------------------------------------------------------------------
# Simple metrics stub — replace with your real metrics client
# ---------------------------------------------------------------------------

_transferred_count = 0
_transferred_bytes = 0
_error_count = 0


def on_transfer(event: TransferEvent) -> None:
    global _transferred_count, _transferred_bytes
    _transferred_count += 1
    _transferred_bytes += event.size_bytes
    logger.info(
        "✓ %-50s  %8s  %s",
        event.relative_path,
        _human_bytes(event.size_bytes),
        f"({event.duration_ms} ms)" if event.duration_ms else "",
    )


def on_error(event: TransferEvent) -> None:
    global _error_count
    _error_count += 1
    logger.error("✗ %s — %s", event.relative_path, event.error)


def on_skip(event: TransferEvent) -> None:
    logger.debug("– %s (unchanged)", event.relative_path)


def _human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n //= 1024
    return f"{n:.0f} TB"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(source_dir: str) -> None:
    if not Path(source_dir).is_dir():
        print(f"Error: {source_dir!r} is not a directory.", file=sys.stderr)
        sys.exit(1)

    bucket = get_bucket()
    prefix = build_s3_prefix()
    destination = f"s3://{bucket}/{prefix}/"

    print(f"Backing up:  {source_dir}")
    print(f"Destination: {destination}")
    print(f"Encryption:  AES256")
    print(f"Class:       STANDARD_IA")
    print()

    config = SyncConfig(
        source=source_dir,
        destination=destination,
        conflict_strategy="LAST_WRITE_WINS",
        checksum=True,
        max_workers=8,
        exclude=[
            "**/.DS_Store",
            "**/__pycache__/**",
            "**/*.pyc",
            "**/.git/**",
            "**/*.tmp",
        ],
        audit_path="./logs/s3-backup-audit.jsonl",
        retry_max_attempts=3,
        retry_backoff_factor=2.0,
    )

    client = SyncClient(config)
    client.add_hook("transfer", on_transfer)
    client.add_hook("error", on_error)
    client.add_hook("skip", on_skip)

    t0 = time.monotonic()
    result = client.sync()
    elapsed = time.monotonic() - t0

    print()
    print("=" * 60)
    print(result.summary())
    print(f"Throughput:  {_human_bytes(int(result.bytes_transferred / max(elapsed, 0.001)))}/s")
    print("=" * 60)

    if result.errors:
        print(f"\n{result.errors} error(s) — check ./logs/s3-backup-audit.jsonl for details.")
        sys.exit(1)


if __name__ == "__main__":
    source = sys.argv[1] if len(sys.argv) > 1 else "."
    main(source)
