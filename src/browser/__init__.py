from .capability_matrix import (
    BrowserCapabilityMatrix,
    CapabilityEntry,
    CapabilityStatus,
)
from .locator_engine import (
    DuplicateLocatorError,
    DynamicIdRejectedError,
    LocatorEngine,
    LocatorSemanticMismatchError,
    LocatorValidationError,
    ObstructedElementError,
    StaleElementError,
)
from .snapshot_manager import (
    InvalidSnapshotIdError,
    InvalidatedSnapshotError,
    SnapshotError,
    SnapshotManager,
    StaleSnapshotError,
)
from .mcp_client import (
    AdapterError,
    BrowserAdapter,
    ElementClickInterceptedAdapterError,
    MCPDisconnectedError,
    NoSuchElementAdapterError,
    SchemaValidationAdapterError,
    SeleniumMCPClient,
    StaleElementAdapterError,
    TimeoutAdapterError,
)

__all__ = [
    "BrowserCapabilityMatrix",
    "CapabilityEntry",
    "CapabilityStatus",
    "DuplicateLocatorError",
    "DynamicIdRejectedError",
    "LocatorEngine",
    "LocatorSemanticMismatchError",
    "LocatorValidationError",
    "ObstructedElementError",
    "StaleElementError",
    "InvalidSnapshotIdError",
    "InvalidatedSnapshotError",
    "SnapshotError",
    "SnapshotManager",
    "StaleSnapshotError",
    "AdapterError",
    "BrowserAdapter",
    "ElementClickInterceptedAdapterError",
    "MCPDisconnectedError",
    "NoSuchElementAdapterError",
    "SchemaValidationAdapterError",
    "SeleniumMCPClient",
    "StaleElementAdapterError",
    "TimeoutAdapterError",
]