"""NSG security rules for OKE, per CNI (pure functions).

Reference: "Network Resource Configuration for Cluster Creation and Deployment"
https://docs.oracle.com/en-us/iaas/Content/ContEng/Concepts/contengnetworkconfig.htm

Rules are expressed between NSGs (Ref("nsg", ...)) instead of subnet CIDRs, so
they keep working regardless of how the subnets are laid out.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple, Union

from .config import AccessConfig
from .model import OSN, Ref

INGRESS = "INGRESS"
EGRESS = "EGRESS"
TCP, UDP, ICMP, ALL = "6", "17", "1", "all"

K8S_API = 6443
PROXYMUX = 12250  # kubelet <-> control plane communication
NODEPORTS = (30000, 32767)
KUBE_PROXY_HEALTH = 10256

NSG_API, NSG_WORKERS, NSG_PODS, NSG_LB = "api", "workers", "pods", "lb"

Peer = Union[str, Ref]  # CIDR, OSN or Ref("nsg", key)
RuleKey = Tuple[str, str, str, str, Optional[int], Optional[int], Optional[int], Optional[int]]


@dataclass(frozen=True)
class Rule:
    direction: str
    protocol: str
    peer: Peer
    port_min: Optional[int] = None
    port_max: Optional[int] = None
    icmp_type: Optional[int] = None
    icmp_code: Optional[int] = None
    description: str = ""

    @property
    def peer_type(self) -> str:
        if isinstance(self.peer, Ref):
            return "NETWORK_SECURITY_GROUP"
        if self.peer == OSN:
            return "SERVICE_CIDR_BLOCK"
        return "CIDR_BLOCK"

    def key(self, resolve: Callable[[Peer], str]) -> RuleKey:
        """Canonical identity used to diff against rules that exist in OCI."""
        return (
            self.direction,
            self.protocol,
            self.peer_type,
            resolve(self.peer),
            self.port_min,
            self.port_max,
            self.icmp_type,
            self.icmp_code,
        )

    def summary(self) -> str:
        arrow = "<-" if self.direction == INGRESS else "->"
        peer = f"nsg:{self.peer.key}" if isinstance(self.peer, Ref) else self.peer
        proto = {TCP: "TCP", UDP: "UDP", ICMP: "ICMP", ALL: "all"}[self.protocol]
        if self.port_min is not None:
            ports = str(self.port_min) if self.port_min == self.port_max else f"{self.port_min}-{self.port_max}"
            proto = f"{proto}/{ports}"
        if self.icmp_type is not None:
            proto = f"{proto} {self.icmp_type},{self.icmp_code}"
        return f"{self.direction:<7} {arrow} {peer:<20} {proto}"


def _tcp(direction: str, peer: Peer, lo: int, hi: Optional[int] = None, desc: str = "") -> Rule:
    return Rule(direction, TCP, peer, lo, hi if hi is not None else lo, description=desc)


def _icmp_mtu(direction: str, peer: Peer) -> Rule:
    return Rule(direction, ICMP, peer, icmp_type=3, icmp_code=4, description="Path MTU discovery")


def _all(direction: str, peer: Peer, desc: str) -> Rule:
    return Rule(direction, ALL, peer, description=desc)


def nsg_keys(native: bool) -> List[str]:
    return [NSG_API, NSG_WORKERS] + ([NSG_PODS] if native else []) + [NSG_LB]


def build(native: bool, access: AccessConfig) -> Dict[str, List[Rule]]:
    """Return NSG key -> rules for the given CNI and access policy."""
    api, workers, pods, lb = (Ref("nsg", k) for k in (NSG_API, NSG_WORKERS, NSG_PODS, NSG_LB))
    internet = "0.0.0.0/0"

    # ---- Kubernetes API endpoint ---------------------------------------
    api_rules = [
        _tcp(INGRESS, workers, K8S_API, desc="Workers -> API Kubernetes"),
        _tcp(INGRESS, workers, PROXYMUX, desc="Workers -> control plane (proxymux)"),
        _icmp_mtu(INGRESS, workers),
        _tcp(EGRESS, OSN, 443, desc="Control plane -> serviços OCI"),
        Rule(EGRESS, TCP, workers, description="Control plane -> workers"),
        _icmp_mtu(EGRESS, workers),
    ]
    for cidr in access.api_allowed_cidrs:
        api_rules.append(_tcp(INGRESS, cidr, K8S_API, desc="Acesso administrativo à API Kubernetes"))

    # ---- Worker nodes ------------------------------------------------------
    worker_rules = [
        _all(INGRESS, workers, "Worker <-> worker (inclui VXLAN do Flannel)"),
        Rule(INGRESS, TCP, api, description="Control plane -> workers"),
        _tcp(INGRESS, lb, NODEPORTS[0], NODEPORTS[1], "Load balancers -> NodePorts"),
        _tcp(INGRESS, lb, KUBE_PROXY_HEALTH, desc="Load balancers -> health check do kube-proxy"),
        _icmp_mtu(INGRESS, internet),
        _all(EGRESS, workers, "Worker <-> worker"),
        _tcp(EGRESS, api, K8S_API, desc="Workers -> API Kubernetes"),
        _tcp(EGRESS, api, PROXYMUX, desc="Workers -> control plane (proxymux)"),
        _icmp_mtu(EGRESS, api),
        Rule(EGRESS, TCP, OSN, description="Workers -> serviços OCI (OCIR, Object Storage)"),
    ]
    for cidr in access.worker_ssh_allowed_cidrs:
        worker_rules.append(_tcp(INGRESS, cidr, 22, desc="SSH administrativo"))
    if access.workers_internet_egress:
        worker_rules.append(_all(EGRESS, internet, "Workers -> internet (via NAT)"))

    # ---- Load balancers ---------------------------------------------------
    lb_rules = []
    for cidr in access.lb_allowed_cidrs:
        for port in access.lb_allowed_ports:
            lb_rules.append(_tcp(INGRESS, cidr, port, desc="Clientes -> listeners do load balancer"))
    lb_rules += [
        _tcp(EGRESS, workers, NODEPORTS[0], NODEPORTS[1], "Load balancers -> NodePorts"),
        _tcp(EGRESS, workers, KUBE_PROXY_HEALTH, desc="Load balancers -> health check do kube-proxy"),
    ]

    rules = {NSG_API: api_rules, NSG_WORKERS: worker_rules, NSG_LB: lb_rules}

    # ---- VCN-Native: pods have VCN IPs and their own NSG ------------------
    if native:
        api_rules += [
            _tcp(INGRESS, pods, K8S_API, desc="Pods -> API Kubernetes"),
            _tcp(INGRESS, pods, PROXYMUX, desc="Pods -> control plane (proxymux)"),
            _all(EGRESS, pods, "Control plane -> pods"),
        ]
        worker_rules += [
            _all(INGRESS, pods, "Pods -> workers"),
            _all(EGRESS, pods, "Workers -> pods"),
        ]
        pod_rules = [
            _all(INGRESS, workers, "Workers -> pods"),
            _all(INGRESS, pods, "Pod <-> pod"),
            _all(INGRESS, api, "Control plane -> pods"),
            _all(EGRESS, pods, "Pod <-> pod"),
            _all(EGRESS, workers, "Pods -> workers"),
            _tcp(EGRESS, api, K8S_API, desc="Pods -> API Kubernetes"),
            _tcp(EGRESS, api, PROXYMUX, desc="Pods -> control plane (proxymux)"),
            _icmp_mtu(EGRESS, api),
            Rule(EGRESS, TCP, OSN, description="Pods -> serviços OCI"),
        ]
        if access.workers_internet_egress:
            pod_rules.append(_all(EGRESS, internet, "Pods -> internet (via NAT)"))
        rules[NSG_PODS] = pod_rules

    return rules
