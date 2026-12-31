"""Read-only, dependency-free client for the project's published snapshots."""
from .client import (
    Client,
    Snapshot,
    SnapshotError,
    UnavailableSource,
    load_snapshot,
)

__all__ = ["Client", "Snapshot", "SnapshotError", "UnavailableSource", "load_snapshot"]
__version__ = "0.1.0"
