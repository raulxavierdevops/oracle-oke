"""Cloud gateway interface.

Every OCI call goes through this interface. oci_gateway.OciGateway implements it
with the OCI Python SDK; the test suite uses an in-memory fake.

Snapshot.attrs per kind:
  vcn              cidr_blocks, dns_label
  service_gateway  service_ids
  route_table      rules: [(destination, destination_type, network_entity_id)]
  security_list    rules: [SlKey]
  nsg              rules: [(RuleKey, rule_id)]
  subnet           cidr_block, vcn_id, public, dns_label, route_table_id, security_list_ids
  cluster          cni_type, kubernetes_version, vcn_id
  node_pool        size, cluster_id, kubernetes_version
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .model import Snapshot
from .rules import RuleKey


class CloudGateway(ABC):
    region: str

    # ---- discovery (read-only) -------------------------------------------
    @abstractmethod
    def get_osn_service(self) -> Dict[str, str]:
        """{'id', 'cidr_block'} of 'All <region> Services in Oracle Services Network'."""

    @abstractmethod
    def get_vcn(self, vcn_id: str) -> Snapshot: ...

    @abstractmethod
    def get_subnet(self, subnet_id: str) -> Snapshot: ...

    @abstractmethod
    def list_vcn_gateways(self, compartment_id: str, vcn_id: str) -> Dict[str, Snapshot]:
        """First AVAILABLE internet/nat/service gateway of the VCN, keyed by kind."""

    @abstractmethod
    def list_vcn_subnets(self, compartment_ids: Sequence[str], vcn_id: str) -> List[Snapshot]: ...

    @abstractmethod
    def find_managed(
        self,
        deployment: str,
        network_compartment: str,
        cluster_compartment: str,
        vcn_ids: Sequence[str],
    ) -> List[Snapshot]:
        """Every live resource tagged with okef-deployment=<deployment>."""

    @abstractmethod
    def kubernetes_versions(self) -> List[str]: ...

    # ---- listings used by the interactive wizard ------------------------
    @abstractmethod
    def list_compartments(self) -> List[Dict[str, str]]:
        """Accessible ACTIVE compartments [{'name', 'id', 'path'}] (tenancy root excluded)."""

    @abstractmethod
    def list_vcns(self, compartment_id: str) -> List[Snapshot]: ...

    @abstractmethod
    def node_shapes(self) -> List[str]:
        """Shapes supported by OKE node pools in the region."""

    @abstractmethod
    def node_images(self, kubernetes_version: str) -> List[Dict[str, str]]:
        """OKE node images [{'name', 'id'}] compatible with the version."""

    @abstractmethod
    def availability_domains(self) -> List[str]: ...

    # ---- service limits (pre-check; see limits.py) ------------------------
    @abstractmethod
    def limit_definitions(self, service: str) -> Dict[str, dict]:
        """Limit name -> {'scope': 'GLOBAL'|'REGION'|'AD'} for a service ('vcn', 'compute', ...)."""

    @abstractmethod
    def limit_available(self, service: str, name: str, availability_domain: Optional[str]) -> Optional[float]:
        """How much of the limit is still available in the tenancy (None if it cannot be read)."""

    # ---- mutation -------------------------------------------------------
    @abstractmethod
    def create(self, kind: str, name: str, attrs: Dict[str, Any], tags: Dict[str, str]) -> str:
        """Create and wait until usable. Returns the OCID."""

    @abstractmethod
    def update(self, kind: str, resource_id: str, attrs: Dict[str, Any]) -> None:
        """Supported: route_table (rules), security_list (rules),
        subnet (route_table_id, security_list_ids), node_pool (name, size)."""

    @abstractmethod
    def delete(self, kind: str, resource_id: str) -> None:
        """Delete and wait until gone."""

    @abstractmethod
    def add_nsg_rules(self, nsg_id: str, rules: List[Tuple[RuleKey, str]]) -> None:
        """rules: [(RuleKey, description)]."""

    @abstractmethod
    def remove_nsg_rules(self, nsg_id: str, rule_ids: List[str]) -> None: ...

    def describe_target(self) -> Optional[str]:
        return None


OKE_SERVICE_POLICY = "Allow service OKE to manage all-resources in tenancy"


def oci_error_hint(code: str, message: str) -> Optional[str]:
    """What to do about well-known OCI errors (None when there is no specific advice)."""
    text = f"{code} {message}".lower()
    if "oke service policy" in text or "required tenancy details" in text:
        return (
            "a tenancy não tem a policy de serviço do OKE. Um administrador cria, no compartment raiz "
            f"(Identity → Policies), a policy com a regra: {OKE_SERVICE_POLICY}. "
            "Ela é criada automaticamente na primeira vez que alguém usa o OKE pelo Console."
        )
    if "limitexceeded" in text:
        return "um limite de serviço da conta foi atingido; veja Governança → Limites, cotas e uso."
    if "notauthorizedornotfound" in text:
        return "o usuário não tem permissão para essa operação, ou o recurso não existe; confira as policies IAM."
    return None
