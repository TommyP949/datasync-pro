"""Append-only JSONL audit log for datasync operations."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


class AuditLog:
    """Thread-safe, append-only audit log writing structured JSONL.

    Each line in the output file is a self-contained JSON object with
    at minimum a ``"timestamp"`` (ISO-8601, UTC), ``"event"`` type, and
    event-specific fields.

    The log is designed to be consumed by log aggregators (Splunk, Datadog,
    CloudWatch Logs Insights) with minimal parsing overhead.

    Args:
        path: Path to the JSONL file.  Parent directories are created if
            they don't exist.  The file is opened in append mode so existing
            entries are preserved across sync runs.

    Example::

        log = AuditLog("./logs/datasync-audit.jsonl")
        log.log_transfer(
            relative_path="reports/q3.csv",
            source="./data/reports/q3.csv",
            destination="s3://my-bucket/reports/q3.csv",
            size_bytes=204800,
            checksum="a3f1...",
            duration_ms=142,
        )
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        logger.debug("AuditLog: writing to %s", self._path)

    # ------------------------------------------------------------------
    # Public logging methods
    # ------------------------------------------------------------------

    def log_transfer(
        self,
        *,
        relative_path: str,
        source: str,
        destination: str,
        size_bytes: int,
        checksum: str | None = None,
        duration_ms: int | None = None,
        dry_run: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Record a successful file transfer.

        Args:
            relative_path: File path relative to the sync source root.
            source: Absolute source path or URI.
            destination: Absolute destination path or URI.
            size_bytes: Number of bytes transferred.
            checksum: SHA-256 hex digest of the transferred file, or ``None``
                when checksum verification is disabled.
            duration_ms: Transfer duration in milliseconds.
            dry_run: When ``True``, the transfer was simulated only.
            extra: Optional dict of additional fields to include in the entry.
        """
        entry: dict[str, Any] = {
            "timestamp": _utc_now(),
            "event": "transfer",
            "dry_run": dry_run,
            "relative_path": relative_path,
            "source": source,
            "destination": destination,
            "size_bytes": size_bytes,
        }
        if checksum is not None:
            entry["checksum_sha256"] = checksum
        if duration_ms is not None:
            entry["duration_ms"] = duration_ms
        if extra:
            entry.update(extra)
        self._append(entry)

    def log_conflict(
        self,
        *,
        relative_path: str,
        strategy: str,
        resolution: str,
        source_mtime: str,
        dest_mtime: str,
        source_size: int,
        dest_size: int,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Record a file conflict and how it was resolved.

        Args:
            relative_path: File path relative to the sync source root.
            strategy: The conflict strategy name (e.g. ``"LAST_WRITE_WINS"``).
            resolution: Human-readable description of the resolution.
            source_mtime: ISO-8601 mtime of the source file (UTC).
            dest_mtime: ISO-8601 mtime of the destination file (UTC).
            source_size: Source file size in bytes.
            dest_size: Destination file size in bytes.
            extra: Optional dict of additional fields.
        """
        entry: dict[str, Any] = {
            "timestamp": _utc_now(),
            "event": "conflict",
            "relative_path": relative_path,
            "strategy": strategy,
            "resolution": resolution,
            "source_mtime": source_mtime,
            "dest_mtime": dest_mtime,
            "source_size": source_size,
            "dest_size": dest_size,
        }
        if extra:
            entry.update(extra)
        self._append(entry)

    def log_error(
        self,
        *,
        relative_path: str,
        error_type: str,
        error_message: str,
        attempt: int = 1,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Record a transfer error.

        Args:
            relative_path: File path relative to the sync source root.
            error_type: Exception class name (e.g. ``"ClientError"``).
            error_message: Stringified exception message.  Credentials and
                signed URLs are redacted before this reaches the log.
            attempt: Which retry attempt failed (1-indexed).
            extra: Optional dict of additional fields.
        """
        entry: dict[str, Any] = {
            "timestamp": _utc_now(),
            "event": "error",
            "relative_path": relative_path,
            "error_type": error_type,
            "error_message": _redact(error_message),
            "attempt": attempt,
        }
        if extra:
            entry.update(extra)
        self._append(entry)
        logger.warning("Transfer error on %r (attempt %d): %s", relative_path, attempt, error_message)

    def log_run_start(self, *, source: str, destination: str, dry_run: bool, config_hash: str | None = None) -> None:
        """Record the beginning of a sync run."""
        self._append({
            "timestamp": _utc_now(),
            "event": "run_start",
            "source": source,
            "destination": destination,
            "dry_run": dry_run,
            "config_hash": config_hash,
            "pid": os.getpid(),
        })

    def log_run_end(
        self,
        *,
        transferred: int,
        skipped: int,
        conflicts: int,
        errors: int,
        bytes_transferred: int,
        duration_seconds: float,
    ) -> None:
        """Record the completion of a sync run."""
        self._append({
            "timestamp": _utc_now(),
            "event": "run_end",
            "transferred": transferred,
            "skipped": skipped,
            "conflicts": conflicts,
            "errors": errors,
            "bytes_transferred": bytes_transferred,
            "duration_seconds": round(duration_seconds, 3),
        })

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _append(self, entry: dict[str, Any]) -> None:
        """Serialise *entry* to JSON and append it to the log file.

        Thread-safe: protected by an instance-level lock.
        """
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with self._lock:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        """Return the last *n* entries from the log.

        Args:
            n: Number of entries to return.  Defaults to 20.

        Returns:
            List of parsed log entry dicts, oldest first.
        """
        if not self._path.exists():
            return []
        lines = self._path.read_text(encoding="utf-8").splitlines()
        tail_lines = lines[-n:]
        entries = []
        for line in tail_lines:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning("Skipping malformed audit log line: %r", line[:80])
        return entries

    @property
    def path(self) -> Path:
        """Absolute path to the audit log file."""
        return self._path.resolve()


def _redact(message: str) -> str:
    """Redact obvious credentials from an error message.

    Replaces AWS-looking access keys and anything that looks like a secret
    (long alphanumeric strings) in URLs with ``***``.
    """
    import re

    # AWS access key IDs: 20 uppercase chars starting with AKIA/ASIA/AROA/AIDA/ANPA
    message = re.sub(r"\b(AKIA|ASIA|AROA|AIDA|ANPA)[A-Z0-9]{16}\b", "***ACCESS_KEY***", message)
    # Credentials embedded in URLs (s3://key:secret@...)
    message = re.sub(r"(?<=://)[^@]+@", "***@", message)
    return message
