"""Core data structures shared by every layer (config, discovery, planner, executor)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# Creation order. Deletion uses the reverse order.
KIND_ORDER = [
    "vcn",
    "internet_gateway",
    "nat_gateway",
    "service_gateway",
    "route_table",
    "security_list",
    "nsg",
    "subnet",
    "cluster",
    "node_pool",
]

NETWORK_KINDS = KIND_ORDER[: KIND_ORDER.index("subnet") + 1]

TAG_DEPLOYMENT = "okef-deployment"
TAG_INSTANCE = "okef-instance"  # unique id of the configuration that owns the resource
TAG_KEY = "okef-key"

# Placeholder for the "All <region> Services in Oracle Services Network" service.
OSN = "OSN"


class OkeFoundationError(Exception):
    """Base error. Messages are shown to the user as-is."""


class ConfigError(OkeFoundationError):
    pass


class PlanBlockedError(OkeFoundationError):
    pass


@dataclass(frozen=True)
class Ref:
    """Reference to another resource's OCID, resolved at execution time."""

    kind: str
    key: str

    @property
    def address(self) -> str:
        return f"{self.kind}.{self.key}"


@dataclass
class Resource:
    """A resource the deployment needs.

    managed=True  -> created and owned by this tool (tagged, removed on destroy).
    managed=False -> pre-existing resource that is only referenced (never changed).
    """

    kind: str
    key: str
    name: str
    attrs: Dict[str, Any] = field(default_factory=dict)
    managed: bool = True
    id: Optional[str] = None

    @property
    def address(self) -> str:
        return f"{self.kind}.{self.key}"


@dataclass
class Snapshot:
    """What exists in OCI for a resource (as returned by the cloud gateway)."""

    kind: str
    id: str
    name: str
    attrs: Dict[str, Any] = field(default_factory=dict)
    tags: Dict[str, str] = field(default_factory=dict)
    compartment_id: Optional[str] = None

    @property
    def address(self) -> Optional[str]:
        key = self.tags.get(TAG_KEY)
        return key if key else None


@dataclass
class Findings:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def extend(self, other: "Findings") -> None:
        self.errors.extend(other.errors)
        self.warnings.extend(other.warnings)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class Inventory:
    """Everything discovered in OCI before planning."""

    osn: Optional[Dict[str, str]] = None  # {"id": ..., "cidr_block": ...}
    vcn: Optional[Snapshot] = None  # pre-existing VCN (extend/existing)
    gateways: Dict[str, Snapshot] = field(default_factory=dict)  # kind -> snapshot
    existing_subnets: Dict[str, Snapshot] = field(default_factory=dict)  # role -> snapshot
    vcn_subnets: List[Snapshot] = field(default_factory=list)  # all subnets in the VCN
    managed: Dict[str, Snapshot] = field(default_factory=dict)  # address -> snapshot
    foreign: List[Snapshot] = field(default_factory=list)  # same deployment name, other instance_id
    duplicates: List[str] = field(default_factory=list)
    kubernetes_versions: List[str] = field(default_factory=list)
    availability_domains: List[str] = field(default_factory=list)
    node_images: Dict[str, List[Dict[str, str]]] = field(default_factory=dict)  # version -> [{name,id}]
