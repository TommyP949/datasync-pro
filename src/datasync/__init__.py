"""datasync-pro — lightweight enterprise data synchronization library.

Public API::

    from datasync import SyncClient, SyncConfig, SyncResult

Typical usage::

    from datasync import SyncClient, SyncConfig

    config = SyncConfig(
        source="./dist/",
        destination="s3://my-bucket/releases/v1.0.0/",
    )
    result = SyncClient(config).sync()
    print(result.summary())
"""

from datasync.config import SyncConfig, load_config
from datasync.sync import SyncClient, SyncResult, TransferEvent

__all__ = [
    "SyncClient",
    "SyncConfig",
    "SyncResult",
    "TransferEvent",
    "load_config",
]

__version__ = "0.4.2"
