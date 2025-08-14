"""Tests for ConflictResolver."""

from __future__ import annotations

import time

import pytest

from datasync.conflict import ConflictRecord, ConflictResolver, ConflictStrategy


NOW = time.time()
OLDER = NOW - 3600   # 1 hour ago
NEWER = NOW + 3600   # 1 hour in the future (for deterministic "newer" tests)


def make_resolver(strategy: str | ConflictStrategy) -> ConflictResolver:
    return ConflictResolver(strategy)


def resolve(resolver: ConflictResolver, *, src_mtime: float = NOW, dst_mtime: float = OLDER,
            src_size: int = 100, dst_size: int = 80) -> ConflictRecord:
    return resolver.resolve(
        relative_path="data/report.csv",
        source_mtime=src_mtime,
        dest_mtime=dst_mtime,
        source_size=src_size,
        dest_size=dst_size,
    )


class TestConflictResolverInit:
    def test_string_strategy_accepted(self):
        resolver = ConflictResolver("LAST_WRITE_WINS")
        assert resolver.strategy == ConflictStrategy.LAST_WRITE_WINS

    def test_enum_strategy_accepted(self):
        resolver = ConflictResolver(ConflictStrategy.SKIP_ON_CONFLICT)
        assert resolver.strategy == ConflictStrategy.SKIP_ON_CONFLICT

    def test_invalid_strategy_raises(self):
        with pytest.raises(ValueError, match="Unknown conflict strategy"):
            ConflictResolver("OBLITERATE_ALL")


class TestLastWriteWins:
    def test_source_newer_should_transfer(self):
        resolver = make_resolver(ConflictStrategy.LAST_WRITE_WINS)
        record = resolve(resolver, src_mtime=NEWER, dst_mtime=OLDER)
        assert resolver.should_transfer(record) is True

    def test_dest_newer_still_transfers(self):
        """LAST_WRITE_WINS overwrites even when destination is newer."""
        resolver = make_resolver(ConflictStrategy.LAST_WRITE_WINS)
        record = resolve(resolver, src_mtime=OLDER, dst_mtime=NEWER)
        assert resolver.should_transfer(record) is True
        assert "overwritten" in record.resolution

    def test_equal_mtime_transfers(self):
        resolver = make_resolver(ConflictStrategy.LAST_WRITE_WINS)
        record = resolve(resolver, src_mtime=NOW, dst_mtime=NOW)
        assert resolver.should_transfer(record) is True


class TestSkipOnConflict:
    def test_should_not_transfer(self):
        resolver = make_resolver(ConflictStrategy.SKIP_ON_CONFLICT)
        record = resolve(resolver)
        assert resolver.should_transfer(record) is False

    def test_resolution_mentions_skip(self):
        resolver = make_resolver(ConflictStrategy.SKIP_ON_CONFLICT)
        record = resolve(resolver)
        assert "skipped" in record.resolution.lower()

    def test_renamed_dest_key_returns_none(self):
        resolver = make_resolver(ConflictStrategy.SKIP_ON_CONFLICT)
        record = resolve(resolver)
        assert resolver.renamed_dest_key(record) is None


class TestRenameOnConflict:
    def test_should_transfer(self):
        resolver = make_resolver(ConflictStrategy.RENAME_ON_CONFLICT)
        record = resolve(resolver)
        assert resolver.should_transfer(record) is True

    def test_renamed_key_contains_timestamp(self):
        resolver = make_resolver(ConflictStrategy.RENAME_ON_CONFLICT)
        record = resolve(resolver)
        renamed = resolver.renamed_dest_key(record)
        assert renamed is not None
        # Should look like data/report.20250901T120000_000000.csv
        assert "report." in renamed
        assert ".csv" in renamed

    def test_renamed_key_preserves_extension(self):
        resolver = make_resolver(ConflictStrategy.RENAME_ON_CONFLICT)
        record = resolver.resolve(
            relative_path="archive/backup.tar.gz",
            source_mtime=NOW,
            dest_mtime=OLDER,
            source_size=1024,
            dest_size=512,
        )
        renamed = resolver.renamed_dest_key(record)
        assert renamed is not None
        assert renamed.endswith(".gz")
