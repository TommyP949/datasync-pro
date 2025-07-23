"""Local filesystem backend for datasync-pro."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any, Iterator

from datasync.backends.base import Backend, BackendError, FileInfo

logger = logging.getLogger(__name__)


class LocalBackend(Backend):
    """Backend implementation for local filesystem paths.

    Uses atomic rename-on-write to avoid leaving partial files on disk
    if the process is interrupted mid-transfer.

    Args:
        root: Absolute or relative path to the directory to sync from/to.
            Created if it does not exist on first :meth:`upload`.

    Example::

        backend = LocalBackend("/mnt/replica/data/")
        for fi in backend.list():
            print(fi.key, fi.size)
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()

    @property
    def root(self) -> Path:
        """Absolute path to the backend root directory."""
        return self._root

    def upload(self, local_path: Path, remote_key: str, **kwargs: Any) -> None:
        """Copy *local_path* into the backend at *remote_key*.

        Uses an intermediate ``.tmp`` file and an atomic ``os.replace()``
        to avoid partial writes.

        Args:
            local_path: Source file to copy from.
            remote_key: Destination path relative to the backend root.
            **kwargs: Unused; accepted for interface compatibility.

        Raises:
            BackendError: If the copy fails.
        """
        dest = self._root / remote_key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        try:
            shutil.copy2(str(local_path), str(tmp))
            os.replace(str(tmp), str(dest))
            logger.debug("LocalBackend.upload: %s -> %s", local_path, dest)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            raise BackendError(f"Failed to upload {local_path} -> {dest}: {exc}") from exc

    def download(self, remote_key: str, local_path: Path, **kwargs: Any) -> None:
        """Copy a file from the backend to *local_path*.

        Args:
            remote_key: Source path relative to the backend root.
            local_path: Where to write the file.
            **kwargs: Unused; accepted for interface compatibility.

        Raises:
            BackendError: If the key does not exist or the copy fails.
        """
        src = self._root / remote_key
        if not src.exists():
            raise BackendError(f"Key not found in LocalBackend: {remote_key!r}")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(str(src), str(local_path))
            logger.debug("LocalBackend.download: %s -> %s", src, local_path)
        except OSError as exc:
            raise BackendError(f"Failed to download {src} -> {local_path}: {exc}") from exc

    def exists(self, key: str) -> bool:
        """Return ``True`` if *key* exists in the backend.

        Args:
            key: Relative path to check.

        Returns:
            ``True`` if the file exists and is a regular file.
        """
        return (self._root / key).is_file()

    def delete(self, key: str) -> None:
        """Delete *key* from the backend.

        Args:
            key: Relative path to delete.

        Raises:
            BackendError: If deletion fails.
        """
        path = self._root / key
        try:
            path.unlink(missing_ok=True)
            logger.debug("LocalBackend.delete: %s", path)
        except OSError as exc:
            raise BackendError(f"Failed to delete {path}: {exc}") from exc

    def list(self, prefix: str = "") -> Iterator[FileInfo]:
        """Enumerate all files under *root* / *prefix*.

        Skips directories, symlinks to directories, and files the process
        cannot read (logs a warning and continues).

        Args:
            prefix: Optional subdirectory to scope the listing.

        Yields:
            :class:`FileInfo` for each regular file, with ``key`` relative
            to :attr:`root`.
        """
        scan_root = self._root / prefix if prefix else self._root
        if not scan_root.exists():
            logger.warning("LocalBackend.list: root does not exist: %s", scan_root)
            return

        for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=False):
            # Sort for deterministic ordering
            dirnames.sort()
            for filename in sorted(filenames):
                abs_path = Path(dirpath) / filename
                try:
                    stat = abs_path.stat()
                except PermissionError:
                    logger.warning("Permission denied, skipping: %s", abs_path)
                    continue
                except OSError as exc:
                    logger.warning("Cannot stat %s: %s", abs_path, exc)
                    continue

                rel_key = abs_path.relative_to(self._root).as_posix()
                yield FileInfo(
                    key=rel_key,
                    size=stat.st_size,
                    mtime=stat.st_mtime,
                )

    def __repr__(self) -> str:
        return f"LocalBackend(root={str(self._root)!r})"
