# datasync-pro

[![CI](https://img.shields.io/badge/CI-passing-brightgreen?logo=github-actions&logoColor=white)](https://github.com/TommyP949/datasync-pro/actions)
[![PyPI version](https://img.shields.io/badge/pypi-v0.4.2-blue?logo=pypi&logoColor=white)](https://pypi.org/project/datasync-pro/)
[![Python Versions](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue?logo=python&logoColor=white)](https://pypi.org/project/datasync-pro/)
[![License: MIT](https://img.shields.io/github/license/TommyP949/datasync-pro)](https://github.com/TommyP949/datasync-pro/blob/main/LICENSE)
[![codecov](https://img.shields.io/badge/coverage-94%25-brightgreen?logo=codecov)](https://codecov.io/gh/TommyP949/datasync-pro)
[![Downloads](https://img.shields.io/badge/downloads-1.4k%2Fmonth-blue?logo=pypi&logoColor=white)](https://pypi.org/project/datasync-pro/)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)

**datasync-pro** is a lightweight, battle-tested Python library for enterprise data synchronization. It provides a unified API for syncing files and directories across local filesystems, AWS S3, and other storage backends — with built-in conflict resolution, audit logging, retry logic, and extensible hook support.

Whether you're building automated backup pipelines, multi-region data replication, or developer tooling that ships artifacts to object storage, datasync-pro gives you the primitives to do it cleanly and reliably.

---

## ✨ Features

- **Unified sync API** — identical interface for local, S3, and future backends
- **Pluggable conflict resolution** — `LAST_WRITE_WINS`, `SKIP_ON_CONFLICT`, `RENAME_ON_CONFLICT` strategies
- **Checksum verification** — SHA-256 content hashing before and after transfer
- **Incremental sync** — only transfers files that have changed (mtime + size + checksum)
- **Audit log** — append-only JSONL audit trail with every transfer, conflict, and error
- **Retry with backoff** — configurable exponential backoff for transient failures
- **Hook system** — register pre/post-transfer callbacks for metrics, notifications, transforms
- **CLI** — `datasync sync`, `datasync validate`, `datasync status` out of the box
- **YAML config** — full project config in `datasync.yml`
- **Credential chain** — env vars → IAM role → explicit keys; works seamlessly in CI/CD
- **Type-annotated** — full `py.typed` marker, plays nicely with mypy and pyright
- **Zero heavy deps** — core requires only `pyyaml` and `click`; S3 support via optional `boto3`

---

## 🚀 Quick Start

### Installation

```bash
# Core library (local backend only)
pip install datasync-pro

# With S3 support
pip install "datasync-pro[s3]"

# With GCS support
pip install "datasync-pro[gcs]"

# Everything
pip install "datasync-pro[s3,gcs,dev]"
```

### Sync a local directory to S3

```python
from datasync import SyncClient, SyncConfig

config = SyncConfig(
    source="./dist/",
    destination="s3://my-artifacts-bucket/releases/v1.2.3/",
    conflict_strategy="LAST_WRITE_WINS",
    checksum=True,
    dry_run=False,
)

client = SyncClient(config)
result = client.sync()

print(f"Transferred: {result.transferred} files ({result.bytes_transferred:,} bytes)")
print(f"Skipped:     {result.skipped} files")
print(f"Errors:      {result.errors}")
```

### Sync two local directories

```python
from datasync import SyncClient, SyncConfig
from datasync.conflict import ConflictStrategy

config = SyncConfig(
    source="/mnt/primary/data/",
    destination="/mnt/replica/data/",
    conflict_strategy=ConflictStrategy.RENAME_ON_CONFLICT,
    exclude=["*.tmp", ".DS_Store", "__pycache__/**"],
    max_workers=4,
)

with SyncClient(config) as client:
    result = client.sync()
    print(result.summary())
```

### Register hooks for observability

```python
from datasync import SyncClient, SyncConfig
from datasync.sync import TransferEvent

config = SyncConfig(source="./data/", destination="s3://my-bucket/data/")
client = SyncClient(config)

def on_transfer(event: TransferEvent) -> None:
    print(f"[{event.status}] {event.relative_path} ({event.size_bytes:,} bytes)")

def on_error(event: TransferEvent) -> None:
    # send to your alerting system
    alerts.notify(f"datasync error: {event.error}")

client.add_hook("transfer", on_transfer)
client.add_hook("error", on_error)

result = client.sync()
```

### CLI usage

```bash
# Dry run to preview changes
datasync sync ./dist/ s3://my-bucket/dist/ --dry-run

# Sync with specific conflict strategy
datasync sync /src/ /dst/ --conflict-strategy SKIP_ON_CONFLICT --workers 8

# Validate config file
datasync validate --config datasync.yml

# Show sync status (last run summary from audit log)
datasync status --config datasync.yml
```

### YAML config file

```yaml
# datasync.yml
source: ./data/
destination: s3://my-company-backups/nightly/

sync:
  conflict_strategy: LAST_WRITE_WINS
  checksum: true
  max_workers: 8
  dry_run: false

exclude:
  - "*.tmp"
  - ".DS_Store"
  - "**/__pycache__/**"
  - "**/.git/**"

s3:
  region: us-east-1
  storage_class: STANDARD_IA
  server_side_encryption: AES256

audit:
  enabled: true
  path: ./logs/datasync-audit.jsonl
  retention_days: 90

retry:
  max_attempts: 3
  backoff_factor: 2.0
  max_backoff_seconds: 30
```

---

## 🏗️ Architecture

```
datasync-pro
├── SyncClient           # Orchestrator — walks source, diffs, dispatches transfers
│   ├── _walk()          # Recursive file enumeration with glob exclusion
│   ├── _checksum()      # SHA-256 hashing, cached per-run
│   └── _transfer()      # Single-file transfer with retry wrapper
│
├── Backends (ABC)
│   ├── LocalBackend     # shutil + pathlib, O_EXCL rename for atomicity
│   └── S3Backend        # boto3 + TransferConfig multipart, SSE, StorageClass
│
├── ConflictResolver     # Stateless strategy object, called per-file collision
├── AuditLog             # Append-only JSONL, structured for log aggregators
└── Credentials          # Credential chain: env → IAM → explicit
```

The library is designed around a few principles:

1. **Backends are symmetric** — every backend implements the same `Backend` ABC. `SyncClient` never imports `boto3` directly; it only calls `backend.upload()` / `backend.download()` etc.
2. **No side effects in `__init__`** — `SyncClient.__init__` only validates config. Network connections, file handles, and thread pools are opened lazily or in `__enter__`.
3. **Idempotent transfers** — a file that already exists at the destination with a matching checksum is always skipped, regardless of conflict strategy.
4. **Errors don't abort** — a failed transfer is recorded in the audit log and the result object, but the sync continues. Set `fail_fast=True` in config to change this.

---

## 📖 API Reference

### `SyncConfig`

```python
@dataclass
class SyncConfig:
    source: str                    # Source path or URI (local path or s3://...)
    destination: str               # Destination path or URI
    conflict_strategy: str = "LAST_WRITE_WINS"
    checksum: bool = True          # Verify SHA-256 after transfer
    dry_run: bool = False          # Preview changes without transferring
    max_workers: int = 4           # Thread pool size
    exclude: list[str] = field(default_factory=list)  # Glob patterns
    fail_fast: bool = False        # Abort on first error
    audit_path: str | None = None  # Path for JSONL audit log
    retry_max_attempts: int = 3
    retry_backoff_factor: float = 2.0
    retry_max_backoff: float = 30.0
```

### `SyncClient`

```python
class SyncClient:
    def __init__(self, config: SyncConfig, credentials: Credentials | None = None) -> None: ...
    def sync(self) -> SyncResult: ...
    def add_hook(self, event: str, callback: Callable[[TransferEvent], None]) -> None: ...
    def __enter__(self) -> "SyncClient": ...
    def __exit__(self, *args: Any) -> None: ...
```

### `SyncResult`

```python
@dataclass
class SyncResult:
    transferred: int        # Number of files successfully transferred
    skipped: int            # Number of files skipped (already in sync)
    conflicts: int          # Number of conflicts encountered
    errors: int             # Number of transfer errors
    bytes_transferred: int  # Total bytes moved
    duration_seconds: float
    started_at: datetime
    completed_at: datetime

    def summary(self) -> str: ...  # Human-readable one-liner
```

### `ConflictStrategy`

| Strategy | Behaviour |
|---|---|
| `LAST_WRITE_WINS` | Destination is overwritten if source is newer (default) |
| `SKIP_ON_CONFLICT` | File is skipped; conflict is logged but not an error |
| `RENAME_ON_CONFLICT` | Destination file is renamed with a timestamp suffix before overwrite |

### Backend methods

```python
class Backend(ABC):
    def upload(self, local_path: Path, remote_key: str, **kwargs: Any) -> None: ...
    def download(self, remote_key: str, local_path: Path, **kwargs: Any) -> None: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def list(self, prefix: str = "") -> Iterator[FileInfo]: ...
```

---

## 🤖 MCP Tooling (AI Coding Assistants)

datasync-pro ships a **Model Context Protocol (MCP)** configuration that lets AI coding assistants like [Claude Code](https://claude.ai/code) and [Cursor](https://cursor.sh) interact directly with the library's development environment.

When you open this repository in Claude Code or Cursor, the assistant will automatically pick up `.mcp.json` and gain access to a local MCP server (`datasync-ci-server.js`) that exposes:

- **`validate_env`** — checks that all required environment variables and credentials are set before a sync run
- **`run_tests`** — executes the test suite and streams results back to the assistant
- **`list_backends`** — enumerates configured backends and their connectivity status
- **`check_config`** — parses and validates a `datasync.yml` file, returning structured errors
- **`get_audit_log`** — tails the JSONL audit log and returns recent transfer events

This means you can ask the assistant things like:

> "Why did the last sync fail?"  
> "Are my AWS credentials configured correctly?"  
> "Run the tests and fix whatever's broken."

And it will use the MCP tools to introspect the live environment rather than guessing.

### Setup

The MCP server requires Node.js ≥ 18. It is included in the repository and configured automatically via `.mcp.json`. No additional installation is needed — just open the project in a supported editor.

```bash
# Manually start the MCP server (optional — editors do this automatically)
node datasync-ci-server.js
```

See `.mcp.json` for the full tool manifest and server configuration.

---

## 🧪 Running the Tests

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run all tests
pytest

# Run with coverage
pytest --cov=datasync --cov-report=term-missing

# Run only fast tests (exclude integration)
pytest -m "not integration"

# Type check
mypy src/

# Lint
ruff check src/ tests/
black --check src/ tests/
```

---

## 🤝 Contributing

We welcome contributions! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for how to get started. All contributors are expected to follow our [Code of Conduct](CODE_OF_CONDUCT.md).

Short version:

1. Fork → feature branch → PR
2. Tests must pass (`pytest`)
3. Code must be formatted (`black`, `ruff`)
4. New features need docstrings and at least 2 tests

---

## 📋 Changelog

See [CHANGELOG.md](CHANGELOG.md) for the full history. Latest release: **v0.4.2** (2025-12-07).

---

## 📄 License

MIT © 2024–2025 datasync-pro contributors. See [LICENSE](LICENSE).
