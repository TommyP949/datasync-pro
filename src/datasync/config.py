"""SyncConfig dataclass and YAML config loader."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(Exception):
    """Raised when a config file is invalid or missing required fields."""


_REQUIRED_FIELDS = ("source", "destination")

_DEFAULTS: dict[str, Any] = {
    "conflict_strategy": "LAST_WRITE_WINS",
    "checksum": True,
    "dry_run": False,
    "max_workers": 4,
    "exclude": [],
    "fail_fast": False,
    "audit_path": None,
    "retry_max_attempts": 3,
    "retry_backoff_factor": 2.0,
    "retry_max_backoff": 30.0,
}


@dataclass(frozen=True)
class SyncConfig:
    """Immutable configuration for a single sync operation.

    Args:
        source: Source path or URI.  Local paths are bare strings or
            ``pathlib.Path``-compatible.  S3 URIs use ``s3://bucket/prefix``.
        destination: Destination path or URI, same format as *source*.
        conflict_strategy: How to handle files that exist at both ends with
            differing content.  One of ``"LAST_WRITE_WINS"``,
            ``"SKIP_ON_CONFLICT"``, or ``"RENAME_ON_CONFLICT"``.
            Defaults to ``"LAST_WRITE_WINS"``.
        checksum: When ``True`` (default), a SHA-256 digest is computed for
            every transferred file and verified against the destination.
            Disabling this speeds up large transfers but loses integrity
            guarantees.
        dry_run: When ``True``, no data is moved; the client logs what *would*
            happen and returns a result with ``transferred == 0``.
        max_workers: Number of threads to use for concurrent transfers.
            Defaults to 4.  Set to 1 for sequential behaviour.
        exclude: List of glob patterns (relative to *source*) to exclude.
            For example: ``["*.tmp", "**/__pycache__/**"]``.
        fail_fast: When ``True``, the first transfer error aborts the entire
            sync.  When ``False`` (default), errors are accumulated and
            reported in the result.
        audit_path: Path to the JSONL audit log.  When ``None`` (default),
            audit logging is disabled.
        retry_max_attempts: Maximum number of attempts for each transfer
            (including the first attempt).  Defaults to 3.
        retry_backoff_factor: Multiplier applied to the delay between retry
            attempts.  Defaults to 2.0 (doubles each time).
        retry_max_backoff: Maximum delay (seconds) between retry attempts.
            Defaults to 30.0.

    Example::

        config = SyncConfig(
            source="./data/",
            destination="s3://my-bucket/data/",
            exclude=["*.log", "tmp/**"],
            max_workers=8,
        )
    """

    source: str
    destination: str
    conflict_strategy: str = "LAST_WRITE_WINS"
    checksum: bool = True
    dry_run: bool = False
    max_workers: int = 4
    exclude: tuple[str, ...] = field(default_factory=tuple)
    fail_fast: bool = False
    audit_path: str | None = None
    retry_max_attempts: int = 3
    retry_backoff_factor: float = 2.0
    retry_max_backoff: float = 30.0

    def __post_init__(self) -> None:
        valid_strategies = {"LAST_WRITE_WINS", "SKIP_ON_CONFLICT", "RENAME_ON_CONFLICT"}
        if self.conflict_strategy not in valid_strategies:
            raise ConfigError(
                f"Invalid conflict_strategy {self.conflict_strategy!r}. "
                f"Must be one of: {', '.join(sorted(valid_strategies))}"
            )
        if self.max_workers < 1:
            raise ConfigError("max_workers must be >= 1")
        if self.retry_max_attempts < 1:
            raise ConfigError("retry_max_attempts must be >= 1")


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> SyncConfig:
    """Load a :class:`SyncConfig` from a YAML file, with optional overrides.

    Searches for ``datasync.yml`` in the current directory when *path* is
    ``None``.  Keyword arguments in *overrides* take precedence over the
    file contents.

    Args:
        path: Path to the YAML config file.  Defaults to ``"datasync.yml"``
            in the current working directory.
        overrides: Optional dict of field values to overlay on top of the
            parsed YAML.  Useful for passing CLI flags over a base config.

    Returns:
        A validated :class:`SyncConfig` instance.

    Raises:
        ConfigError: If the file is not found, is not valid YAML, or is
            missing required fields (``source``, ``destination``).

    Example::

        # Load from default location
        config = load_config()

        # Load from explicit path, with a dry-run override
        config = load_config("configs/prod.yml", overrides={"dry_run": True})
    """
    if path is None:
        path = Path.cwd() / "datasync.yml"

    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    # Flatten nested sections (sync:, s3:, audit:, retry:) into a flat dict
    flat = _flatten_config(raw)

    # Apply defaults for any missing fields
    merged: dict[str, Any] = {**_DEFAULTS, **flat}

    # Apply CLI/programmatic overrides
    if overrides:
        merged.update({k: v for k, v in overrides.items() if v is not None})

    # Validate required fields
    for field_name in _REQUIRED_FIELDS:
        if not merged.get(field_name):
            raise ConfigError(
                f"Missing required config field: '{field_name}'.  "
                f"Add it to {path} or pass it as an override."
            )

    # Normalise exclude to a tuple (YAML gives us a list)
    merged["exclude"] = tuple(merged.get("exclude") or [])

    # Expand environment variables in source/destination
    merged["source"] = os.path.expandvars(merged["source"])
    merged["destination"] = os.path.expandvars(merged["destination"])

    # Keep only the fields SyncConfig knows about
    known = {f.name for f in SyncConfig.__dataclass_fields__.values()}  # type: ignore[attr-defined]
    filtered = {k: v for k, v in merged.items() if k in known}

    return SyncConfig(**filtered)


def _flatten_config(raw: dict[str, Any]) -> dict[str, Any]:
    """Flatten the nested YAML structure into a flat field dict.

    Maps nested YAML sections to flat ``SyncConfig`` field names::

        sync:
          max_workers: 8
        ->  {"max_workers": 8}

        audit:
          path: ./logs/audit.jsonl
        ->  {"audit_path": "./logs/audit.jsonl"}

        retry:
          max_attempts: 5
        ->  {"retry_max_attempts": 5}
    """
    flat: dict[str, Any] = {}

    # Top-level scalar fields
    for key in ("source", "destination", "conflict_strategy", "exclude"):
        if key in raw:
            flat[key] = raw[key]

    # [sync] section
    sync_section: dict[str, Any] = raw.get("sync", {}) or {}
    for key in ("conflict_strategy", "checksum", "dry_run", "max_workers", "fail_fast"):
        if key in sync_section:
            flat[key] = sync_section[key]

    # [audit] section
    audit_section: dict[str, Any] = raw.get("audit", {}) or {}
    if audit_section.get("enabled") and audit_section.get("path"):
        flat["audit_path"] = audit_section["path"]

    # [retry] section
    retry_section: dict[str, Any] = raw.get("retry", {}) or {}
    rename_map = {
        "max_attempts": "retry_max_attempts",
        "backoff_factor": "retry_backoff_factor",
        "max_backoff_seconds": "retry_max_backoff",
    }
    for yaml_key, field_name in rename_map.items():
        if yaml_key in retry_section:
            flat[field_name] = retry_section[yaml_key]

    return flat
