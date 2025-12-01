#!/usr/bin/env python3
"""Basic local-to-local sync example.

Shows the minimum code required to sync one directory to another.
Run from the repo root after installing:

    pip install -e .
    python examples/basic_sync.py
"""

import logging
import tempfile
from pathlib import Path

from datasync import SyncClient, SyncConfig
from datasync.conflict import ConflictStrategy

# Show INFO-level logs so we can see what's happening
logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")


def main() -> None:
    # Create a temporary source directory with some sample files
    with tempfile.TemporaryDirectory(prefix="datasync-src-") as src_dir:
        with tempfile.TemporaryDirectory(prefix="datasync-dst-") as dst_dir:
            # Populate source
            src = Path(src_dir)
            (src / "reports").mkdir()
            (src / "reports" / "q1.csv").write_text("quarter,revenue\nQ1,1200000\n")
            (src / "reports" / "q2.csv").write_text("quarter,revenue\nQ2,1450000\n")
            (src / "config.yml").write_text("env: production\nregion: us-east-1\n")
            (src / "cache" / "tmp.bin").mkdir(parents=True)
            (src / "cache" / "tmp.bin").rmdir()
            (src / "cache").mkdir(exist_ok=True)
            (src / "cache" / "session.tmp").write_text("temporary")

            print(f"Source:      {src_dir}")
            print(f"Destination: {dst_dir}")
            print()

            # Configure the sync
            config = SyncConfig(
                source=src_dir,
                destination=dst_dir,
                conflict_strategy=ConflictStrategy.LAST_WRITE_WINS,
                checksum=True,
                exclude=["**/*.tmp", "cache/**"],   # skip temp files
                max_workers=2,
            )

            # Register a hook to print each transferred file
            def on_transfer(event):
                print(f"  ✓  {event.relative_path:40s}  {event.size_bytes:>8,} bytes")

            client = SyncClient(config)
            client.add_hook("transfer", on_transfer)

            # Run the sync
            print("First sync (all files are new):")
            result = client.sync()
            print()
            print(result.summary())
            print()

            # Modify one file and re-sync
            (src / "reports" / "q1.csv").write_text("quarter,revenue\nQ1,1300000\n")  # updated

            print("\nSecond sync (only q1.csv changed):")
            result2 = client.sync()
            print()
            print(result2.summary())


if __name__ == "__main__":
    main()
