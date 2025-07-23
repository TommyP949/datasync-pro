"""Main SyncClient orchestrator."""

from __future__ import annotations

import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from datasync.audit import AuditLog
from datasync.auth import Credentials
from datasync.backends.base import Backend, FileInfo
from datasync.config import SyncConfig
from datasync.conflict import ConflictRecord, ConflictResolver, ConflictStrategy

logger = logging.getLogger(__name__)


@dataclass
class TransferEvent:
    """Payload passed to hook callbacks.

    Attributes:
        relative_path: File path relative to the sync source root.
        source: Absolute source path or URI.
        destination: Absolute destination path or URI.
        size_bytes: File size in bytes.
        status: One of ``"transfer"``, ``"skip"``, ``"conflict"``, ``"error"``.
        checksum: SHA-256 hex digest, or ``None`` when verification is off.
        duration_ms: Transfer duration in milliseconds, or ``None`` if not yet
            complete.
        error: The exception that caused a failure, or ``None``.
        conflict: Conflict record, or ``None`` if no conflict occurred.
    """

    relative_path: str
    source: str
    destination: str
    size_bytes: int
    status: str
    checksum: str | None = None
    duration_ms: int | None = None
    error: Exception | None = None
    conflict: ConflictRecord | None = None


@dataclass
class SyncResult:
    """Summary of a completed sync operation.

    Attributes:
        transferred: Number of files successfully transferred.
        skipped: Number of files already in sync (no transfer needed).
        conflicts: Number of conflicts encountered.
        errors: Number of transfer errors.
        bytes_transferred: Total bytes moved.
        duration_seconds: Wall-clock duration of the sync run.
        started_at: UTC datetime when the sync started.
        completed_at: UTC datetime when the sync finished.
        errors_detail: List of ``(relative_path, exception)`` tuples for each
            failed transfer.
    """

    transferred: int = 0
    skipped: int = 0
    conflicts: int = 0
    errors: int = 0
    bytes_transferred: int = 0
    duration_seconds: float = 0.0
    started_at: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))
    completed_at: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))
    errors_detail: list[tuple[str, Exception]] = field(default_factory=list)

    def summary(self) -> str:
        """Return a human-readable one-line summary of the sync result.

        Returns:
            A string like
            ``"Sync complete: 42 transferred (1.2 MB), 3 skipped, 0 errors — 2m 14s"``
        """
        mb = self.bytes_transferred / (1024 * 1024)
        size_str = f"{mb:.1f} MB" if mb >= 1 else f"{self.bytes_transferred:,} bytes"

        secs = int(self.duration_seconds)
        if secs >= 60:
            duration_str = f"{secs // 60}m {secs % 60}s"
        else:
            duration_str = f"{secs}s"

        parts = [
            f"Sync complete: {self.transferred} transferred ({size_str})",
            f"{self.skipped} skipped",
            f"{self.conflicts} conflicts",
            f"{self.errors} errors",
            f"— {duration_str}",
        ]
        return ", ".join(parts[:4]) + " " + parts[4]

    @property
    def ok(self) -> bool:
        """Return ``True`` if the sync completed with no errors."""
        return self.errors == 0


class SyncClient:
    """Orchestrates a sync operation between a source and destination backend.

    Args:
        config: A :class:`~datasync.config.SyncConfig` describing the sync.
        credentials: Optional :class:`~datasync.auth.Credentials`.  When
            ``None``, credentials are resolved automatically from the
            environment / IAM chain.

    Usage as a context manager (recommended — ensures thread pool teardown)::

        with SyncClient(config) as client:
            result = client.sync()

    Usage without context manager::

        client = SyncClient(config)
        result = client.sync()
        # Thread pool is shut down lazily on GC
    """

    def __init__(
        self,
        config: SyncConfig,
        credentials: Credentials | None = None,
    ) -> None:
        self._config = config
        self._credentials = credentials or Credentials()
        self._hooks: dict[str, list[Callable[[TransferEvent], None]]] = {
            "transfer": [],
            "skip": [],
            "conflict": [],
            "error": [],
        }
        self._audit: AuditLog | None = (
            AuditLog(config.audit_path) if config.audit_path else None
        )
        self._resolver = ConflictResolver(config.conflict_strategy)
        self._checksum_cache: dict[str, str] = {}
        self._executor: ThreadPoolExecutor | None = None

    # ------------------------------------------------------------------
    # Context manager protocol
    # ------------------------------------------------------------------

    def __enter__(self) -> "SyncClient":
        self._executor = ThreadPoolExecutor(max_workers=self._config.max_workers)
        return self

    def __exit__(self, *args: Any) -> None:
        if self._executor:
            self._executor.shutdown(wait=True)
            self._executor = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def sync(self) -> SyncResult:
        """Execute the sync operation.

        Walks the source backend, compares each file against the destination,
        and transfers files that have changed.  Conflict resolution, checksum
        verification, and audit logging are applied as configured.

        Returns:
            A :class:`SyncResult` with counts and timing.

        Raises:
            RuntimeError: If ``fail_fast=True`` and a transfer error occurs.
        """
        result = SyncResult(started_at=datetime.now(tz=timezone.utc))
        t_start = time.monotonic()

        source_backend = self._make_backend(self._config.source)
        dest_backend = self._make_backend(self._config.destination)

        if self._audit:
            import hashlib as _hl
            import json as _json
            cfg_hash = _hl.sha256(
                _json.dumps(self._config.__dict__, sort_keys=True, default=str).encode()
            ).hexdigest()[:16]
            self._audit.log_run_start(
                source=self._config.source,
                destination=self._config.destination,
                dry_run=self._config.dry_run,
                config_hash=cfg_hash,
            )

        # Build destination index for fast existence/mtime lookups
        logger.info("Indexing destination: %s", self._config.destination)
        dest_index: dict[str, FileInfo] = {}
        for fi in dest_backend.list():
            dest_index[fi.key] = fi

        # Walk source and collect work items
        logger.info("Walking source: %s", self._config.source)
        work_items: list[tuple[str, FileInfo]] = []
        for fi in self._walk(source_backend):
            work_items.append((fi.key, fi))

        logger.info("Found %d source files; %d destination files indexed", len(work_items), len(dest_index))

        # Dispatch transfers (concurrent or sequential)
        own_executor = self._executor is None
        executor = self._executor or ThreadPoolExecutor(max_workers=self._config.max_workers)
        try:
            futures = {
                executor.submit(
                    self._transfer,
                    key,
                    fi,
                    dest_index.get(key),
                    source_backend,
                    dest_backend,
                ): key
                for key, fi in work_items
            }

            for future in as_completed(futures):
                key = futures[future]
                try:
                    event = future.result()
                except Exception as exc:
                    # Shouldn't happen — _transfer() catches internally — but be safe
                    logger.exception("Unexpected error processing %r", key)
                    result.errors += 1
                    result.errors_detail.append((key, exc))
                    if self._config.fail_fast:
                        raise RuntimeError(f"fail_fast: aborting after error on {key!r}") from exc
                    continue

                if event.status == "transfer":
                    result.transferred += 1
                    result.bytes_transferred += event.size_bytes
                elif event.status == "skip":
                    result.skipped += 1
                elif event.status == "conflict":
                    result.conflicts += 1
                    if self._resolver.strategy == ConflictStrategy.SKIP_ON_CONFLICT:
                        result.skipped += 1
                    else:
                        result.transferred += 1
                        result.bytes_transferred += event.size_bytes
                elif event.status == "error":
                    result.errors += 1
                    if event.error:
                        result.errors_detail.append((key, event.error))
                    if self._config.fail_fast:
                        raise RuntimeError(
                            f"fail_fast: aborting after error on {key!r}"
                        ) from event.error
        finally:
            if own_executor:
                executor.shutdown(wait=True)

        result.completed_at = datetime.now(tz=timezone.utc)
        result.duration_seconds = time.monotonic() - t_start

        if self._audit:
            self._audit.log_run_end(
                transferred=result.transferred,
                skipped=result.skipped,
                conflicts=result.conflicts,
                errors=result.errors,
                bytes_transferred=result.bytes_transferred,
                duration_seconds=result.duration_seconds,
            )

        logger.info(result.summary())
        return result

    def add_hook(self, event: str, callback: Callable[[TransferEvent], None]) -> None:
        """Register a callback for a transfer lifecycle event.

        Args:
            event: One of ``"transfer"``, ``"skip"``, ``"conflict"``,
                ``"error"``.
            callback: A callable that accepts a single
                :class:`TransferEvent` argument.  Callbacks are invoked
                synchronously in the transfer thread — keep them fast.

        Raises:
            ValueError: If *event* is not a recognised event name.

        Example::

            client.add_hook("transfer", lambda e: metrics.increment(
                "datasync.transfer", tags={"path": e.relative_path}
            ))
        """
        if event not in self._hooks:
            raise ValueError(
                f"Unknown hook event {event!r}. Valid events: {list(self._hooks)}"
            )
        self._hooks[event].append(callback)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _walk(self, backend: Backend) -> Iterator[FileInfo]:
        """Yield :class:`FileInfo` objects for each non-excluded source file.

        Args:
            backend: The source backend to enumerate.

        Yields:
            :class:`FileInfo` objects, one per file.
        """
        import fnmatch

        for fi in backend.list():
            excluded = False
            for pattern in self._config.exclude:
                if fnmatch.fnmatch(fi.key, pattern):
                    excluded = True
                    logger.debug("Excluding %r (matches pattern %r)", fi.key, pattern)
                    break
            if not excluded:
                yield fi

    def _transfer(
        self,
        key: str,
        source_fi: FileInfo,
        dest_fi: FileInfo | None,
        source_backend: Backend,
        dest_backend: Backend,
    ) -> TransferEvent:
        """Transfer a single file from source to destination.

        Handles existence checks, conflict resolution, checksum verification,
        retries, and audit logging.  Never raises — errors are captured in the
        returned :class:`TransferEvent`.

        Args:
            key: Relative file key / path.
            source_fi: :class:`FileInfo` for the source file.
            dest_fi: :class:`FileInfo` for the destination file, or ``None``
                if the file does not exist at the destination.
            source_backend: Backend for reading.
            dest_backend: Backend for writing.

        Returns:
            A :class:`TransferEvent` reflecting the outcome.
        """
        import tempfile

        event = TransferEvent(
            relative_path=key,
            source=self._config.source,
            destination=self._config.destination,
            size_bytes=source_fi.size,
            status="skip",
        )

        try:
            # Fast skip: destination exists and is identical
            if dest_fi is not None and self._is_in_sync(source_fi, dest_fi):
                logger.debug("Skip (in sync): %s", key)
                event.status = "skip"
                self._fire_hooks("skip", event)
                return event

            # Conflict: destination exists but content differs
            if dest_fi is not None:
                record = self._resolver.resolve(
                    relative_path=key,
                    source_mtime=source_fi.mtime or 0.0,
                    dest_mtime=dest_fi.mtime or 0.0,
                    source_size=source_fi.size,
                    dest_size=dest_fi.size,
                )
                event.conflict = record

                if self._audit:
                    self._audit.log_conflict(
                        relative_path=key,
                        strategy=record.strategy.value,
                        resolution=record.resolution,
                        source_mtime=record.source_mtime.isoformat(),
                        dest_mtime=record.dest_mtime.isoformat(),
                        source_size=record.source_size,
                        dest_size=record.dest_size,
                    )

                if not self._resolver.should_transfer(record):
                    event.status = "conflict"
                    self._fire_hooks("conflict", event)
                    return event

                # For RENAME_ON_CONFLICT, we need to rename the existing dest
                if record.strategy == ConflictStrategy.RENAME_ON_CONFLICT:
                    renamed = self._resolver.renamed_dest_key(record)
                    if renamed:
                        logger.debug("Renaming conflict: %s -> %s", key, renamed)
                        # Download existing dest, re-upload under new key
                        with tempfile.NamedTemporaryFile(delete=False) as tmp:
                            tmp_path = Path(tmp.name)
                        try:
                            dest_backend.download(key, tmp_path)
                            dest_backend.upload(tmp_path, renamed)
                        finally:
                            tmp_path.unlink(missing_ok=True)

            # Perform the transfer (with retry)
            if self._config.dry_run:
                logger.info("[dry-run] Would transfer: %s", key)
                event.status = "transfer" if dest_fi is None else "conflict"
                self._fire_hooks(event.status, event)
                return event

            t0 = time.monotonic()
            checksum = self._do_transfer_with_retry(key, source_fi, source_backend, dest_backend)
            duration_ms = int((time.monotonic() - t0) * 1000)

            event.status = "conflict" if dest_fi is not None else "transfer"
            event.checksum = checksum
            event.duration_ms = duration_ms

            if self._audit:
                self._audit.log_transfer(
                    relative_path=key,
                    source=self._config.source,
                    destination=self._config.destination,
                    size_bytes=source_fi.size,
                    checksum=checksum,
                    duration_ms=duration_ms,
                    dry_run=False,
                )

            self._fire_hooks(event.status, event)

        except Exception as exc:
            logger.error("Transfer failed for %r: %s", key, exc)
            event.status = "error"
            event.error = exc
            if self._audit:
                self._audit.log_error(
                    relative_path=key,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                )
            self._fire_hooks("error", event)

        return event

    def _do_transfer_with_retry(
        self,
        key: str,
        source_fi: FileInfo,
        source_backend: Backend,
        dest_backend: Backend,
    ) -> str | None:
        """Execute a single-file transfer with exponential backoff retry.

        Args:
            key: Relative file key.
            source_fi: Metadata of the source file.
            source_backend: Backend to read from.
            dest_backend: Backend to write to.

        Returns:
            SHA-256 hex digest if checksum is enabled, else ``None``.

        Raises:
            Exception: Re-raises the last exception after all retry attempts
                are exhausted.
        """
        import tempfile

        cfg = self._config
        last_exc: Exception | None = None

        for attempt in range(1, cfg.retry_max_attempts + 1):
            try:
                with tempfile.NamedTemporaryFile(delete=False) as tmp:
                    tmp_path = Path(tmp.name)

                try:
                    source_backend.download(key, tmp_path)
                    checksum: str | None = None
                    if cfg.checksum:
                        checksum = self._checksum(tmp_path)
                    dest_backend.upload(tmp_path, key)
                    return checksum
                finally:
                    tmp_path.unlink(missing_ok=True)

            except Exception as exc:
                last_exc = exc
                if attempt < cfg.retry_max_attempts:
                    delay = min(
                        cfg.retry_backoff_factor ** (attempt - 1),
                        cfg.retry_max_backoff,
                    )
                    logger.warning(
                        "Transfer error on %r (attempt %d/%d), retrying in %.1fs: %s",
                        key,
                        attempt,
                        cfg.retry_max_attempts,
                        delay,
                        exc,
                    )
                    time.sleep(delay)
                    if self._audit:
                        self._audit.log_error(
                            relative_path=key,
                            error_type=type(exc).__name__,
                            error_message=str(exc),
                            attempt=attempt,
                        )

        assert last_exc is not None
        raise last_exc

    def _checksum(self, path: Path) -> str:
        """Compute and cache the SHA-256 digest of a local file.

        Args:
            path: Path to the file to hash.

        Returns:
            Lowercase hex-encoded SHA-256 digest.
        """
        key = str(path)
        if key not in self._checksum_cache:
            sha256 = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    sha256.update(chunk)
            self._checksum_cache[key] = sha256.hexdigest()
        return self._checksum_cache[key]

    def _is_in_sync(self, source: FileInfo, dest: FileInfo) -> bool:
        """Return ``True`` if source and destination are considered identical.

        Fast path: size and mtime match → skip.
        Slow path: size matches but mtime differs → compute checksum.

        Args:
            source: :class:`FileInfo` from the source backend.
            dest: :class:`FileInfo` from the destination backend.

        Returns:
            ``True`` if the files are in sync and no transfer is needed.
        """
        if source.size != dest.size:
            return False
        # If both have mtimes and they match, trust them
        if source.mtime is not None and dest.mtime is not None:
            if abs(source.mtime - dest.mtime) < 2.0:  # 2s tolerance for FAT fs
                return True
        # Sizes match but mtimes differ or unavailable — fall back to checksum
        if self._config.checksum and source.checksum and dest.checksum:
            return source.checksum == dest.checksum
        return False

    def _fire_hooks(self, event: str, transfer_event: TransferEvent) -> None:
        """Invoke all registered callbacks for *event*.

        Args:
            event: Event name (``"transfer"``, ``"skip"``, etc.)
            transfer_event: The event payload.
        """
        for callback in self._hooks.get(event, []):
            try:
                callback(transfer_event)
            except Exception:
                logger.exception("Hook callback raised an exception (swallowed)")

    def _make_backend(self, uri: str) -> Backend:
        """Instantiate the correct backend for the given URI.

        Args:
            uri: A local path or ``s3://bucket/prefix`` URI.

        Returns:
            A concrete :class:`Backend` implementation.

        Raises:
            ValueError: If the URI scheme is not supported.
        """
        from datasync.backends.local import LocalBackend
        from datasync.backends.s3 import S3Backend

        if uri.startswith("s3://"):
            return S3Backend(uri, credentials=self._credentials)
        if "://" not in uri:
            return LocalBackend(uri)
        scheme = uri.split("://")[0]
        raise ValueError(
            f"Unsupported backend scheme {scheme!r}. "
            "Supported: local paths, s3://"
        )
