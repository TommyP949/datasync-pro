"""Abstract base class for datasync storage backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


@dataclass
class FileInfo:
    """Metadata about a single file returned by :meth:`Backend.list`.

    Attributes:
        key: Relative path / object key within the backend's root.
        size: File size in bytes.
        mtime: Last-modified time as a Unix timestamp (float, UTC), or
            ``None`` if unavailable.
        checksum: Pre-computed checksum (e.g. ETag from S3), or ``None``.
        extra: Any backend-specific metadata (storage class, content type,
            etc.).
    """

    key: str
    size: int
    mtime: float | None = None
    checksum: str | None = None
    extra: dict[str, Any] | None = None


class BackendError(Exception):
    """Base exception for backend I/O errors."""


class Backend(ABC):
    """Abstract base class for datasync storage backends.

    All backends must implement this interface.  :class:`~datasync.sync.SyncClient`
    only ever calls methods on this ABC — it has no direct knowledge of S3,
    GCS, or any other concrete backend.

    Implementors should:

    * Be thread-safe (methods may be called concurrently by the client's
      thread pool).
    * Raise :class:`BackendError` (or a subclass) for I/O failures.
    * Not buffer entire files in memory — stream large files via temporary
      local files passed through :meth:`upload` / :meth:`download`.
    """

    @abstractmethod
    def upload(self, local_path: Path, remote_key: str, **kwargs: Any) -> None:
        """Upload a local file to the backend.

        Args:
            local_path: Path to the local file to upload.
            remote_key: Destination key / relative path within the backend.
            **kwargs: Backend-specific options (e.g. ``ContentType``,
                ``StorageClass``).

        Raises:
            BackendError: On I/O failure.
        """

    @abstractmethod
    def download(self, remote_key: str, local_path: Path, **kwargs: Any) -> None:
        """Download a file from the backend to a local path.

        Args:
            remote_key: Source key / relative path within the backend.
            local_path: Where to write the downloaded file.  Parent
                directories will be created if they don't exist.
            **kwargs: Backend-specific options.

        Raises:
            BackendError: On I/O failure or if the key does not exist.
        """

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return ``True`` if the given key exists in the backend.

        Args:
            key: Relative key / path to check.

        Returns:
            ``True`` if the key exists, ``False`` otherwise.

        Raises:
            BackendError: On I/O failure (not on a simple "not found").
        """

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete a key from the backend.

        Args:
            key: Relative key / path to delete.

        Raises:
            BackendError: On I/O failure.
        """

    @abstractmethod
    def list(self, prefix: str = "") -> Iterator[FileInfo]:
        """Enumerate all objects in the backend under *prefix*.

        Args:
            prefix: Optional prefix to filter results.  An empty string
                (default) lists everything.

        Yields:
            :class:`FileInfo` objects, in no guaranteed order.

        Raises:
            BackendError: On I/O failure.
        """

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}()"
