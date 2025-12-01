# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Added
- Azure Blob Storage backend (in progress, tracking #47)
- `SyncConfig.include` patterns (allowlist complement to `exclude`)
- `datasync diff` CLI command to show pending changes without syncing

### Changed
- `AuditLog` now rotates files daily when `retention_days` is set

---

## [0.4.2] — 2025-12-07

### Fixed
- **Critical:** `LocalBackend.upload()` could leave a partial file on disk when an exception occurred mid-write. The write now goes to a `.tmp` sibling and is renamed atomically on success. (#61)
- `S3Backend.list()` did not correctly handle keys containing Unicode characters in bucket names with dot notation. (#58)
- `ConflictResolver` with `RENAME_ON_CONFLICT` generated duplicate suffixes when multiple sync runs occurred within the same second. The suffix now includes microseconds. (#55)
- `load_config()` raised an unhelpful `KeyError` when a required field was missing from YAML; now raises `ConfigError` with a clear message. (#52)

### Changed
- `SyncResult.summary()` now reports elapsed time in a human-readable format (`2m 14s` instead of `134.2s`). (#60)
- Upgraded minimum `boto3` version from `1.26` to `1.34` to pick up S3 Express One Zone support.

### Security
- Credentials are now redacted from all log output and audit entries. Previously, the `endpoint_url` field could expose credentials embedded in a URL. (#59)

---

## [0.4.0] — 2025-10-15

### Added
- **Hook system** — `SyncClient.add_hook(event, callback)` lets callers register pre/post-transfer callbacks. Supported events: `"transfer"`, `"skip"`, `"conflict"`, `"error"`. (#38)
- **`datasync status` CLI command** — reads the audit log and prints a summary of the most recent sync run. (#41)
- **`fail_fast` config option** — when `True`, the sync aborts on the first transfer error rather than continuing and accumulating errors. (#35)
- `SyncResult.errors_detail` — a list of `(relative_path, exception)` tuples for detailed post-run inspection. (#35)
- `S3Backend` now supports `server_side_encryption` (`AES256` or `aws:kms`) and `kms_key_id` config options. (#43)
- `S3Backend` now supports `storage_class` config option (e.g. `STANDARD_IA`, `GLACIER_IR`). (#43)
- Python 3.13 is now officially tested and supported.

### Changed
- **Breaking:** `SyncConfig` is now a frozen dataclass. Mutating a config after construction raises `FrozenInstanceError`. Create a new config with `dataclasses.replace()`. (#37)
- `SyncClient.sync()` now uses a `ThreadPoolExecutor` by default (was sequential). Set `max_workers=1` to restore sequential behaviour. (#34)
- Audit log entries now include `checksum_source` and `checksum_dest` fields when checksum verification is enabled. (#40)
- `Credentials` now prefers `AWS_PROFILE` over default profile when both are set, matching the behaviour of the AWS CLI. (#44)

### Deprecated
- `SyncClient.run()` is deprecated in favour of `SyncClient.sync()`. It will be removed in v0.5.0. (#36)

### Fixed
- `_walk()` could raise `PermissionError` on directories the process lacked read access to; it now logs a warning and continues. (#32)
- Checksum cache was not invalidated when a file was modified between the diff phase and transfer phase. (#39)
- `S3Backend.exists()` incurred a full `HeadObject` call even for keys known to exist in the current-run listing cache. (#42)

---

## [0.3.0] — 2025-09-02

### Added
- Initial public release on PyPI.
- `SyncClient` with local-to-local and local-to-S3 sync.
- `SyncConfig` dataclass with YAML loader (`load_config()`).
- `ConflictResolver` with `LAST_WRITE_WINS`, `SKIP_ON_CONFLICT`, `RENAME_ON_CONFLICT`.
- `AuditLog` writing structured JSONL.
- `Credentials` class with env-var and IAM role support.
- `LocalBackend` and `S3Backend` (boto3, multipart upload via `TransferConfig`).
- `datasync sync` and `datasync validate` CLI commands.
- SHA-256 checksum verification post-transfer.
- Glob-pattern `exclude` list in config.
- Incremental sync (mtime + size fast path, checksum fallback).
- `examples/basic_sync.py` and `examples/s3_backup.py`.
- Full test suite with 100 % line coverage on core modules.
- `py.typed` marker — library is fully typed.

---

[Unreleased]: https://github.com/datasync-pro/datasync-pro/compare/v0.4.2...HEAD
[0.4.2]: https://github.com/datasync-pro/datasync-pro/compare/v0.4.0...v0.4.2
[0.4.0]: https://github.com/datasync-pro/datasync-pro/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/datasync-pro/datasync-pro/releases/tag/v0.3.0
