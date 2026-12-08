"""Service limit pre-check: what the plan creates must fit in the tenancy's limits.

The OCI only reports an exhausted limit (e.g. NAT Gateway in Free Tier accounts) when
the resource is created, halfway through an apply. This check runs at plan time.
Limit names are discovered from the tenancy's limit definitions by pattern, and the
check fails open: a limit it cannot identify or read becomes a warning, never an error.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Dict, List, Optional, Tuple

from . import planner as P
from .gateway import CloudGateway
from .model import Findings

# kind -> (service, name pattern, label, how to get around it)
_NETWORK = {
    "vcn": ("vcn", r"^vcn-count$", "VCN", "remova VCNs sem uso ou use uma VCN existente (network.mode: extend)"),
    "nat_gateway": (
        "vcn",
        r"^(nat-gateway|ngw)[a-z-]*-count$",
        "NAT Gateway",
        "desative a saída para a internet (access.workers_internet_egress: false), "
        "migre a conta para Pay As You Go ou peça aumento de limite",
    ),
    "internet_gateway": ("vcn", r"^(internet-gateway|igw)[a-z-]*-count$", "Internet Gateway", "peça aumento de limite"),
    "service_gateway": ("vcn", r"^(service-gateway|sgw)[a-z-]*-count$", "Service Gateway", "peça aumento de limite"),
    "cluster": ("container-engine", r"^cluster-count$", "clusters OKE", "remova clusters sem uso ou peça aumento de limite"),
}
NODE_HINT = "reduza ocpus/memory_gbs/size, escolha outro shape ou peça aumento de limite"


def shape_family(shape: str) -> Optional[str]:
    """VM.Standard.E5.Flex -> standard-e5, VM.Standard.A1.Flex -> standard-a1, VM.Standard3.Flex -> standard3."""
    parts = [p.lower() for p in shape.split(".")[1:] if p.lower() != "flex"]
    return "-".join(parts) if parts and shape.endswith(".Flex") else None


class _Limits:
    def __init__(self, gw: CloudGateway):
        self.gw = gw
        self.defs: Dict[str, Dict[str, dict]] = {}

    def find(self, service: str, pattern: str) -> Optional[Tuple[str, dict]]:
        if service not in self.defs:
            self.defs[service] = self.gw.limit_definitions(service)
        for name, meta in sorted(self.defs[service].items()):
            if re.search(pattern, name):
                return name, meta
        return None

    def available(self, service: str, name: str, meta: dict, ads: List[str]) -> Optional[float]:
        if meta.get("scope") == "AD":
            values = [self.gw.limit_available(service, name, ad) for ad in ads]
            return None if any(v is None for v in values) else sum(values)
        return self.gw.limit_available(service, name, None)


def check(plan: P.Plan, gw: CloudGateway) -> Findings:
    f = Findings()
    creates = [a for a in plan.actions if a.op == P.CREATE]
    if not creates:
        return f
    lim = _Limits(gw)
    unknown: List[str] = []
    try:
        for kind, count in sorted(Counter(a.kind for a in creates).items()):
            if kind not in _NETWORK:
                continue
            service, pattern, label, hint = _NETWORK[kind]
            _require(f, lim, unknown, service, pattern, count, [], label, hint)
        for a in creates:
            if a.kind == "node_pool":
                _check_pool(f, lim, unknown, a)
    except Exception as exc:  # noqa: BLE001 - the pre-check must never block on its own failure
        first = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:160]
        f.warn(
            "Não foi possível verificar os limites de serviço da conta "
            f"({first}). Confira em Governança → Limites, cotas e uso."
        )
        return f
    if unknown:
        f.warn(f"Limites não verificados (não identificados nesta conta): {', '.join(unknown)}")
    return f


def _check_pool(f: Findings, lim: _Limits, unknown: List[str], a: P.Action) -> None:
    attrs = a.resource.attrs
    family = shape_family(attrs["shape"])
    if not family or not attrs.get("ocpus"):
        unknown.append(f"{a.address} ({attrs['shape']})")
        return
    ads = sorted({p["availability_domain"] for p in attrs["placement"]})
    size = attrs["size"]
    label = f"{a.address}: {attrs['shape']}"
    _require(f, lim, unknown, "compute", rf"^{re.escape(family)}-core-count$", size * attrs["ocpus"], ads,
             f"{label} OCPUs", NODE_HINT)
    _require(f, lim, unknown, "compute", rf"^{re.escape(family)}-memory-count$", size * attrs["memory_gbs"], ads,
             f"{label} memória (GB)", NODE_HINT)


def _require(f, lim, unknown, service, pattern, needed, ads, label, hint) -> None:
    found = lim.find(service, pattern)
    if not found:
        unknown.append(label)
        return
    name, meta = found
    available = lim.available(service, name, meta, ads)
    if available is None:
        unknown.append(label)
        return
    if available < needed:
        f.error(
            f"Limite da conta insuficiente para {label}: o plano precisa de {needed:g}, "
            f"disponível {available:g} (limite '{service}/{name}'). Para seguir: {hint}"
        )


def nat_available(gw: CloudGateway) -> Optional[bool]:
    """True/False when the NAT Gateway limit can be read, None otherwise (for the wizard)."""
    try:
        lim = _Limits(gw)
        found = lim.find("vcn", _NETWORK["nat_gateway"][1])
        if not found:
            return None
        value = lim.available("vcn", found[0], found[1], [])
        return None if value is None else value >= 1
    except Exception:  # noqa: BLE001
        return None
