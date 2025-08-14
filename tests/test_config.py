"""Tests for SyncConfig and load_config()."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from datasync.config import ConfigError, SyncConfig, load_config


class TestSyncConfigDefaults:
    def test_required_fields_only(self):
        cfg = SyncConfig(source="./src", destination="./dst")
        assert cfg.conflict_strategy == "LAST_WRITE_WINS"
        assert cfg.checksum is True
        assert cfg.dry_run is False
        assert cfg.max_workers == 4
        assert cfg.exclude == ()
        assert cfg.fail_fast is False
        assert cfg.audit_path is None
        assert cfg.retry_max_attempts == 3
        assert cfg.retry_backoff_factor == 2.0
        assert cfg.retry_max_backoff == 30.0

    def test_invalid_conflict_strategy_raises(self):
        with pytest.raises(ConfigError, match="Invalid conflict_strategy"):
            SyncConfig(source="./src", destination="./dst", conflict_strategy="OBLITERATE")

    def test_max_workers_zero_raises(self):
        with pytest.raises(ConfigError, match="max_workers must be >= 1"):
            SyncConfig(source="./src", destination="./dst", max_workers=0)

    def test_frozen_dataclass(self):
        cfg = SyncConfig(source="./src", destination="./dst")
        with pytest.raises(Exception):  # FrozenInstanceError
            cfg.source = "./other"  # type: ignore[misc]


class TestLoadConfig:
    def _write_yaml(self, tmp_path: Path, data: dict) -> Path:
        cfg_file = tmp_path / "datasync.yml"
        cfg_file.write_text(yaml.dump(data))
        return cfg_file

    def test_load_minimal_config(self, tmp_path):
        path = self._write_yaml(tmp_path, {"source": "./data", "destination": "s3://bucket/data"})
        cfg = load_config(path)
        assert cfg.source == "./data"
        assert cfg.destination == "s3://bucket/data"
        assert cfg.conflict_strategy == "LAST_WRITE_WINS"

    def test_load_config_with_nested_sections(self, tmp_path):
        raw = {
            "source": "./src",
            "destination": "./dst",
            "sync": {"max_workers": 8, "dry_run": True, "checksum": False},
            "audit": {"enabled": True, "path": "./logs/audit.jsonl"},
            "retry": {"max_attempts": 5, "backoff_factor": 3.0},
        }
        path = self._write_yaml(tmp_path, raw)
        cfg = load_config(path)

        assert cfg.max_workers == 8
        assert cfg.dry_run is True
        assert cfg.checksum is False
        assert cfg.audit_path == "./logs/audit.jsonl"
        assert cfg.retry_max_attempts == 5
        assert cfg.retry_backoff_factor == 3.0

    def test_load_config_missing_source_raises(self, tmp_path):
        path = self._write_yaml(tmp_path, {"destination": "s3://bucket/data"})
        with pytest.raises(ConfigError, match="source"):
            load_config(path)

    def test_load_config_missing_file_raises(self, tmp_path):
        with pytest.raises(ConfigError, match="not found"):
            load_config(tmp_path / "nonexistent.yml")

    def test_load_config_overrides_take_precedence(self, tmp_path):
        path = self._write_yaml(tmp_path, {"source": "./src", "destination": "./dst"})
        cfg = load_config(path, overrides={"dry_run": True, "max_workers": 16})
        assert cfg.dry_run is True
        assert cfg.max_workers == 16

    def test_load_config_invalid_yaml_raises(self, tmp_path):
        path = tmp_path / "datasync.yml"
        path.write_text("key: [\nbad yaml")
        with pytest.raises(ConfigError, match="Invalid YAML"):
            load_config(path)
