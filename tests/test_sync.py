"""Tests for SyncClient."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from datasync.backends.base import FileInfo
from datasync.backends.local import LocalBackend
from datasync.config import SyncConfig
from datasync.sync import SyncClient, SyncResult, TransferEvent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_config(src: Path, dst: Path, **kwargs) -> SyncConfig:
    return SyncConfig(source=str(src), destination=str(dst), **kwargs)


def write_file(path: Path, content: bytes = b"hello world") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSyncClientInit:
    def test_default_credentials(self, tmp_path):
        cfg = make_config(tmp_path / "src", tmp_path / "dst")
        client = SyncClient(cfg)
        assert client._config is cfg
        assert client._credentials is not None

    def test_hook_registration_valid_events(self, tmp_path):
        cfg = make_config(tmp_path / "src", tmp_path / "dst")
        client = SyncClient(cfg)
        callback = MagicMock()
        client.add_hook("transfer", callback)
        assert callback in client._hooks["transfer"]

    def test_hook_registration_invalid_event_raises(self, tmp_path):
        cfg = make_config(tmp_path / "src", tmp_path / "dst")
        client = SyncClient(cfg)
        with pytest.raises(ValueError, match="Unknown hook event"):
            client.add_hook("nonexistent_event", MagicMock())


class TestSyncTransfersNewFiles:
    def test_sync_transfers_new_files(self, tmp_path):
        """Files present in source but absent from destination are transferred."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        write_file(src / "report.csv", b"id,name\n1,Alice\n")
        write_file(src / "data/metrics.json", b'{"ok": true}')

        cfg = make_config(src, dst, checksum=False)
        result = SyncClient(cfg).sync()

        assert result.transferred == 2
        assert result.skipped == 0
        assert result.errors == 0
        assert (dst / "report.csv").exists()
        assert (dst / "data" / "metrics.json").exists()

    def test_sync_skips_already_synced_files(self, tmp_path):
        """Files identical in source and destination (same mtime + size) are skipped."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        content = b"stable content"
        write_file(src / "stable.txt", content)

        # First sync to populate destination
        cfg = make_config(src, dst, checksum=False)
        SyncClient(cfg).sync()

        # Second sync — nothing should move
        result = SyncClient(cfg).sync()
        assert result.transferred == 0
        assert result.skipped == 1

    def test_sync_dry_run_transfers_nothing(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        write_file(src / "file.txt", b"data")

        cfg = make_config(src, dst, dry_run=True, checksum=False)
        result = SyncClient(cfg).sync()

        # In dry-run mode, the file is NOT physically copied
        assert not (dst / "file.txt").exists()
        # But the result reports it would have been transferred
        assert result.transferred == 1

    def test_sync_respects_exclude_patterns(self, tmp_path):
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        write_file(src / "keep.csv", b"data")
        write_file(src / "ignore.tmp", b"temp")
        write_file(src / "logs/app.log", b"log line")

        cfg = make_config(src, dst, exclude=("*.tmp", "logs/**"), checksum=False)
        result = SyncClient(cfg).sync()

        assert result.transferred == 1
        assert (dst / "keep.csv").exists()
        assert not (dst / "ignore.tmp").exists()
        assert not (dst / "logs" / "app.log").exists()


class TestSyncChecksumVerification:
    def test_checksum_is_computed(self, tmp_path):
        """When checksum=True, hook events include a non-empty checksum field."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        write_file(src / "data.bin", b"\x00" * 1024)

        events: list[TransferEvent] = []
        cfg = make_config(src, dst, checksum=True)
        client = SyncClient(cfg)
        client.add_hook("transfer", events.append)
        client.sync()

        assert len(events) == 1
        assert events[0].checksum is not None
        assert len(events[0].checksum) == 64  # SHA-256 hex

    def test_checksum_matches_expected(self, tmp_path):
        """Checksum reported in hook event matches manual SHA-256."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        content = b"deterministic content"
        write_file(src / "file.txt", content)

        expected = hashlib.sha256(content).hexdigest()

        events: list[TransferEvent] = []
        cfg = make_config(src, dst, checksum=True)
        client = SyncClient(cfg)
        client.add_hook("transfer", events.append)
        client.sync()

        assert events[0].checksum == expected


class TestSyncHooks:
    def test_error_hook_fires_on_bad_source(self, tmp_path):
        """When a source file disappears mid-sync, the error hook fires."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        write_file(src / "phantom.txt", b"content")

        error_events: list[TransferEvent] = []
        cfg = make_config(src, dst, checksum=False, retry_max_attempts=1)
        client = SyncClient(cfg)
        client.add_hook("error", error_events.append)

        # Monkey-patch the backend download to raise
        original_make = client._make_backend
        def patched_make(uri):
            backend = original_make(uri)
            if isinstance(backend, LocalBackend) and uri == str(src):
                orig_download = backend.download
                def bad_download(key, path, **kw):
                    raise OSError("simulated read error")
                backend.download = bad_download
            return backend
        client._make_backend = patched_make

        result = client.sync()
        assert result.errors == 1
        assert len(error_events) == 1
        assert error_events[0].status == "error"


class TestSyncContextManager:
    def test_context_manager_cleans_up_executor(self, tmp_path):
        cfg = make_config(tmp_path / "src", tmp_path / "dst")
        with SyncClient(cfg) as client:
            assert client._executor is not None
        # After exiting, executor is shut down
        assert client._executor is None
