"""AWS S3 backend for datasync-pro, using boto3."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from datasync.backends.base import Backend, BackendError, FileInfo

if TYPE_CHECKING:
    from datasync.auth import Credentials

logger = logging.getLogger(__name__)

# Multipart thresholds (boto3 defaults: 8 MB threshold, 8 MB chunksize)
_MULTIPART_THRESHOLD = 8 * 1024 * 1024   # 8 MB
_MULTIPART_CHUNKSIZE = 8 * 1024 * 1024   # 8 MB
_MAX_CONCURRENCY = 4


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    """Parse an ``s3://bucket/prefix`` URI into ``(bucket, prefix)``.

    Args:
        uri: An S3 URI.

    Returns:
        A ``(bucket, prefix)`` tuple.  *prefix* may be an empty string.

    Raises:
        ValueError: If the URI is not a valid S3 URI.
    """
    if not uri.startswith("s3://"):
        raise ValueError(f"Not an S3 URI: {uri!r}")
    rest = uri[5:]  # strip "s3://"
    if "/" in rest:
        bucket, prefix = rest.split("/", 1)
    else:
        bucket, prefix = rest, ""
    if not bucket:
        raise ValueError(f"S3 URI has no bucket: {uri!r}")
    return bucket, prefix.rstrip("/")


class S3Backend(Backend):
    """Backend implementation for AWS S3 (using boto3).

    Supports multipart uploads, server-side encryption, storage class
    selection, and retry logic delegated to botocore's built-in retry handler.

    Args:
        uri: S3 URI in the form ``s3://bucket/prefix``.
        credentials: Optional :class:`~datasync.auth.Credentials`.  When
            ``None``, boto3's default credential chain is used.
        region: AWS region name.  Defaults to the value in *credentials*
            or ``"us-east-1"``.
        storage_class: S3 storage class for uploaded objects (e.g.
            ``"STANDARD"``, ``"STANDARD_IA"``, ``"GLACIER_IR"``).
        server_side_encryption: SSE algorithm (``"AES256"`` or
            ``"aws:kms"``).
        kms_key_id: KMS key ID when ``server_side_encryption="aws:kms"``.

    Example::

        from datasync.auth import Credentials
        from datasync.backends.s3 import S3Backend

        backend = S3Backend(
            "s3://my-bucket/backups/2025/",
            storage_class="STANDARD_IA",
            server_side_encryption="AES256",
        )
        for fi in backend.list():
            print(fi.key, fi.size)
    """

    def __init__(
        self,
        uri: str,
        credentials: "Credentials | None" = None,
        region: str | None = None,
        storage_class: str | None = None,
        server_side_encryption: str | None = None,
        kms_key_id: str | None = None,
    ) -> None:
        try:
            import boto3
            from boto3.s3.transfer import TransferConfig as BotoTransferConfig
        except ImportError as exc:
            raise ImportError(
                "S3 support requires boto3. Install it with: pip install 'datasync-pro[s3]'"
            ) from exc

        self._bucket, self._prefix = _parse_s3_uri(uri)
        self._uri = uri
        self._storage_class = storage_class
        self._sse = server_side_encryption
        self._kms_key_id = kms_key_id

        # Build boto3 session
        session_kwargs: dict[str, Any] = {}
        if credentials is not None:
            session_kwargs.update(credentials.to_boto3_kwargs())
        if region:
            session_kwargs["region_name"] = region

        session = boto3.Session(**session_kwargs)
        self._s3 = session.client("s3")

        self._transfer_config = BotoTransferConfig(
            multipart_threshold=_MULTIPART_THRESHOLD,
            multipart_chunksize=_MULTIPART_CHUNKSIZE,
            max_concurrency=_MAX_CONCURRENCY,
            use_threads=True,
        )

        # In-run listing cache: {key -> FileInfo}
        self._listing_cache: dict[str, FileInfo] | None = None

        logger.debug("S3Backend: bucket=%r prefix=%r", self._bucket, self._prefix)

    # ------------------------------------------------------------------
    # Key mapping helpers
    # ------------------------------------------------------------------

    def _full_key(self, relative_key: str) -> str:
        """Prepend the backend prefix to a relative key."""
        if self._prefix:
            return f"{self._prefix}/{relative_key}"
        return relative_key

    def _relative_key(self, full_key: str) -> str:
        """Strip the backend prefix from an S3 object key."""
        if self._prefix and full_key.startswith(self._prefix + "/"):
            return full_key[len(self._prefix) + 1:]
        return full_key

    # ------------------------------------------------------------------
    # Backend interface
    # ------------------------------------------------------------------

    def upload(self, local_path: Path, remote_key: str, **kwargs: Any) -> None:
        """Upload *local_path* to S3 at *remote_key*.

        Uses boto3's managed transfer (multipart for large files).

        Args:
            local_path: Local file to upload.
            remote_key: Destination key relative to the backend prefix.
            **kwargs: Extra ``ExtraArgs`` passed directly to
                ``boto3.upload_file`` (e.g. ``ContentType``).

        Raises:
            BackendError: On S3 error.
        """
        s3_key = self._full_key(remote_key)
        extra_args: dict[str, Any] = {}
        if self._storage_class:
            extra_args["StorageClass"] = self._storage_class
        if self._sse:
            extra_args["ServerSideEncryption"] = self._sse
        if self._kms_key_id and self._sse == "aws:kms":
            extra_args["SSEKMSKeyId"] = self._kms_key_id
        extra_args.update(kwargs.get("ExtraArgs", {}))

        try:
            self._s3.upload_file(
                Filename=str(local_path),
                Bucket=self._bucket,
                Key=s3_key,
                ExtraArgs=extra_args or None,
                Config=self._transfer_config,
            )
            logger.debug("S3Backend.upload: s3://%s/%s (%d bytes)", self._bucket, s3_key, local_path.stat().st_size)
        except Exception as exc:
            raise BackendError(f"S3 upload failed for {s3_key!r}: {exc}") from exc

    def download(self, remote_key: str, local_path: Path, **kwargs: Any) -> None:
        """Download an S3 object to *local_path*.

        Args:
            remote_key: S3 object key relative to the backend prefix.
            local_path: Local path to write the downloaded file to.
            **kwargs: Unused; accepted for interface compatibility.

        Raises:
            BackendError: If the key does not exist or S3 returns an error.
        """
        s3_key = self._full_key(remote_key)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._s3.download_file(
                Bucket=self._bucket,
                Key=s3_key,
                Filename=str(local_path),
                Config=self._transfer_config,
            )
            logger.debug("S3Backend.download: s3://%s/%s -> %s", self._bucket, s3_key, local_path)
        except Exception as exc:
            # Distinguish 404 from other errors
            error_code = getattr(getattr(exc, "response", None), "get", lambda k, d=None: None)("Error", {}).get("Code")
            if error_code == "404" or error_code == "NoSuchKey":
                raise BackendError(f"S3 key not found: s3://{self._bucket}/{s3_key}") from exc
            raise BackendError(f"S3 download failed for {s3_key!r}: {exc}") from exc

    def exists(self, key: str) -> bool:
        """Return ``True`` if the S3 object exists.

        Uses the in-run listing cache when available to avoid extra API calls.

        Args:
            key: Relative key to check.

        Returns:
            ``True`` if the object exists.
        """
        if self._listing_cache is not None:
            return key in self._listing_cache

        s3_key = self._full_key(key)
        try:
            self._s3.head_object(Bucket=self._bucket, Key=s3_key)
            return True
        except Exception as exc:
            error_code = getattr(getattr(exc, "response", None), "get", lambda k, d=None: None)("Error", {}).get("Code")
            if error_code in ("404", "NoSuchKey", "403"):
                return False
            raise BackendError(f"S3 head_object failed for {s3_key!r}: {exc}") from exc

    def delete(self, key: str) -> None:
        """Delete an S3 object.

        Args:
            key: Relative key to delete.

        Raises:
            BackendError: On S3 error.
        """
        s3_key = self._full_key(key)
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=s3_key)
            logger.debug("S3Backend.delete: s3://%s/%s", self._bucket, s3_key)
        except Exception as exc:
            raise BackendError(f"S3 delete failed for {s3_key!r}: {exc}") from exc

    def list(self, prefix: str = "") -> Iterator[FileInfo]:
        """List all S3 objects under the backend prefix.

        Uses paginated ``list_objects_v2`` for buckets with > 1000 objects.
        Results are cached for the lifetime of this backend instance so that
        :meth:`exists` can skip unnecessary ``HeadObject`` calls.

        Args:
            prefix: Optional additional prefix to scope the listing.

        Yields:
            :class:`FileInfo` objects with key relative to the backend root.
        """
        full_prefix = self._full_key(prefix) if prefix else (self._prefix + "/" if self._prefix else "")
        paginator = self._s3.get_paginator("list_objects_v2")

        self._listing_cache = {}

        try:
            for page in paginator.paginate(Bucket=self._bucket, Prefix=full_prefix):
                for obj in page.get("Contents", []):
                    s3_key: str = obj["Key"]
                    # Skip "directory" placeholder objects
                    if s3_key.endswith("/"):
                        continue
                    rel_key = self._relative_key(s3_key)
                    # ETag from S3 is an MD5 hex (or multipart composite) wrapped in quotes
                    etag = obj.get("ETag", "").strip('"') or None
                    mtime_dt = obj.get("LastModified")
                    mtime = mtime_dt.timestamp() if mtime_dt else None

                    fi = FileInfo(
                        key=rel_key,
                        size=obj.get("Size", 0),
                        mtime=mtime,
                        checksum=etag,
                        extra={"StorageClass": obj.get("StorageClass")},
                    )
                    self._listing_cache[rel_key] = fi
                    yield fi

        except Exception as exc:
            raise BackendError(
                f"S3 list failed for s3://{self._bucket}/{full_prefix}: {exc}"
            ) from exc

    def __repr__(self) -> str:
        return f"S3Backend(uri={self._uri!r})"
