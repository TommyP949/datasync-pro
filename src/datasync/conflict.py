"""Conflict resolution strategies for datasync-pro."""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


class ConflictStrategy(str, enum.Enum):
    """Enum of supported conflict resolution strategies.

    Use the string values in YAML config or CLI flags;
    use the enum members in Python code.
    """

    LAST_WRITE_WINS = "LAST_WRITE_WINS"
    """Overwrite the destination file if the source is newer (or if mtimes
    cannot be compared).  This is the default strategy."""

    SKIP_ON_CONFLICT = "SKIP_ON_CONFLICT"
    """Leave the destination file untouched.  The conflict is recorded in the
    audit log and counted in ``SyncResult.conflicts``, but it is not an
    error."""

    RENAME_ON_CONFLICT = "RENAME_ON_CONFLICT"
    """Rename the destination file (appending a timestamp suffix) before
    writing the new version, preserving both copies."""


@dataclass
class ConflictRecord:
    """Details of a detected conflict.

    Attributes:
        relative_path: Path of the file, relative to the sync root.
        source_mtime: Modification time of the source file (UTC).
        dest_mtime: Modification time of the destination file (UTC).
        source_size: Size in bytes of the source file.
        dest_size: Size in bytes of the destination file.
        strategy: The strategy that was applied.
        resolution: Human-readable description of what was done.
    """

    relative_path: str
    source_mtime: datetime
    dest_mtime: datetime
    source_size: int
    dest_size: int
    strategy: ConflictStrategy
    resolution: str


class ConflictResolver:
    """Stateless conflict resolver.

    One resolver instance can be reused across many transfers within a sync
    run.  All state is kept in the caller's data structures, not here.

    Args:
        strategy: The :class:`ConflictStrategy` to apply.  Accepts both enum
            members and their string values.

    Example::

        from datasync.conflict import ConflictResolver, ConflictStrategy

        resolver = ConflictResolver(ConflictStrategy.RENAME_ON_CONFLICT)
        record = resolver.resolve(
            relative_path="reports/q3.csv",
            source_mtime=src_stat.st_mtime,
            dest_mtime=dst_stat.st_mtime,
            source_size=src_stat.st_size,
            dest_size=dst_stat.st_size,
        )
        if record.strategy == ConflictStrategy.RENAME_ON_CONFLICT:
            os.rename(dest_path, record.resolution)  # resolution = new dest name
    """

    def __init__(self, strategy: ConflictStrategy | str = ConflictStrategy.LAST_WRITE_WINS) -> None:
        if isinstance(strategy, str):
            try:
                strategy = ConflictStrategy(strategy)
            except ValueError as exc:
                raise ValueError(
                    f"Unknown conflict strategy {strategy!r}. "
                    f"Valid values: {[s.value for s in ConflictStrategy]}"
                ) from exc
        self.strategy = strategy

    def resolve(
        self,
        relative_path: str,
        source_mtime: float,
        dest_mtime: float,
        source_size: int,
        dest_size: int,
    ) -> ConflictRecord:
        """Evaluate a conflict and return a resolution record.

        Args:
            relative_path: File path relative to the sync source root.
            source_mtime: Source file modification time (Unix timestamp).
            dest_mtime: Destination file modification time (Unix timestamp).
            source_size: Source file size in bytes.
            dest_size: Destination file size in bytes.

        Returns:
            A :class:`ConflictRecord` describing what should be done.  The
            caller is responsible for *actually* acting on the resolution; this
            method is pure (no I/O side effects).

        Note:
            When ``strategy == LAST_WRITE_WINS`` and mtimes are equal, the
            source is considered *newer* (and wins) to stay deterministic.
        """
        src_dt = datetime.fromtimestamp(source_mtime, tz=timezone.utc)
        dst_dt = datetime.fromtimestamp(dest_mtime, tz=timezone.utc)

        logger.debug(
            "Conflict on %r: src_mtime=%s src_size=%d dst_mtime=%s dst_size=%d strategy=%s",
            relative_path,
            src_dt.isoformat(),
            source_size,
            dst_dt.isoformat(),
            dest_size,
            self.strategy.value,
        )

        if self.strategy == ConflictStrategy.SKIP_ON_CONFLICT:
            resolution = f"skipped — keeping existing destination file"
            logger.info("Conflict SKIP: %s", relative_path)

        elif self.strategy == ConflictStrategy.RENAME_ON_CONFLICT:
            suffix = dst_dt.strftime("%Y%m%dT%H%M%S_%f")
            path_obj = Path(relative_path)
            new_name = f"{path_obj.stem}.{suffix}{path_obj.suffix}"
            renamed_path = str(path_obj.with_name(new_name))
            resolution = renamed_path
            logger.info("Conflict RENAME: %s -> %s", relative_path, renamed_path)

        else:
            # LAST_WRITE_WINS
            if source_mtime >= dest_mtime:
                resolution = "overwritten — source is newer or same age"
            else:
                resolution = "overwritten — LAST_WRITE_WINS (destination was newer)"
            logger.info("Conflict OVERWRITE: %s", relative_path)

        return ConflictRecord(
            relative_path=relative_path,
            source_mtime=src_dt,
            dest_mtime=dst_dt,
            source_size=source_size,
            dest_size=dest_size,
            strategy=self.strategy,
            resolution=resolution,
        )

    def should_transfer(self, record: ConflictRecord) -> bool:
        """Return ``True`` if the transfer should proceed given this record.

        Args:
            record: A :class:`ConflictRecord` returned by :meth:`resolve`.

        Returns:
            ``False`` only when strategy is ``SKIP_ON_CONFLICT``.
        """
        return self.strategy != ConflictStrategy.SKIP_ON_CONFLICT

    def renamed_dest_key(self, record: ConflictRecord) -> str | None:
        """Return the new destination key to use for a rename conflict.

        Args:
            record: A :class:`ConflictRecord` with strategy
                ``RENAME_ON_CONFLICT``.

        Returns:
            The new destination key/path, or ``None`` if not applicable.
        """
        if record.strategy == ConflictStrategy.RENAME_ON_CONFLICT:
            return record.resolution
        return None
