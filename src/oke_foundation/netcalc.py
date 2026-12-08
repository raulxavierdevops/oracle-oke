"""CIDR helpers (pure functions)."""
from __future__ import annotations

import ipaddress
from typing import Iterable, List, Optional, Tuple

# OCI reserves the first two and the last address of every subnet.
OCI_RESERVED_PER_SUBNET = 3


def parse(cidr: str) -> ipaddress.IPv4Network:
    try:
        net = ipaddress.ip_network(cidr, strict=True)
    except ValueError as exc:
        raise ValueError(f"CIDR inválido '{cidr}': {exc}") from None
    if net.version != 4:
        raise ValueError(f"CIDR '{cidr}' não é IPv4")
    return net


def is_valid(cidr: str) -> bool:
    try:
        parse(cidr)
        return True
    except ValueError:
        return False


def overlaps(a: str, b: str) -> bool:
    return parse(a).overlaps(parse(b))


def contained_in_any(cidr: str, supernets: Iterable[str]) -> bool:
    net = parse(cidr)
    return any(net.subnet_of(parse(s)) for s in supernets)


def usable_ips(cidr: str) -> int:
    return max(parse(cidr).num_addresses - OCI_RESERVED_PER_SUBNET, 0)


def first_overlap(named: List[Tuple[str, str]]) -> Optional[Tuple[str, str]]:
    """Return the first pair of names whose CIDRs overlap, or None."""
    for i, (name_a, cidr_a) in enumerate(named):
        for name_b, cidr_b in named[i + 1 :]:
            if overlaps(cidr_a, cidr_b):
                return name_a, name_b
    return None


# Preferred size per subnet role. Small blocks first keeps a large VCN readable:
# 10.0.0.0/28, 10.0.1.0/24, 10.0.16.0/20, 10.0.64.0/18.
PREFERRED_PREFIX = {"api": 28, "lb": 24, "workers": 20, "pods": 18}
SMALLEST_PREFIX = 28


def _allocate(vcns, used, prefixes: dict, order: List[str]) -> Optional[dict]:
    used = list(used)
    result = {}
    for role in order:
        prefix = prefixes[role]
        placed = None
        for vcn in vcns:
            if prefix < vcn.prefixlen:
                continue
            placed = next((c for c in vcn.subnets(new_prefix=prefix) if not any(c.overlaps(u) for u in used)), None)
            if placed:
                break
        if placed is None:
            return None
        used.append(placed)
        result[role] = str(placed)
    return result


def suggest_layout(vcn_cidrs: List[str], taken: Iterable[str], roles: Iterable[str]) -> dict:
    """Suggest a free, aligned CIDR per role inside the VCN, avoiding `taken` blocks.

    Starts from the preferred sizes and shrinks every block by one bit at a time
    (never below /28) until all roles fit. Returns {} when nothing fits.
    """
    wanted = [r for r in PREFERRED_PREFIX if r in set(roles)]
    used = [parse(c) for c in taken]
    vcns = [parse(c) for c in vcn_cidrs]
    for shrink in range(0, SMALLEST_PREFIX + 1):
        prefixes = {r: min(PREFERRED_PREFIX[r] + shrink, SMALLEST_PREFIX) for r in wanted}
        for order in (wanted, sorted(wanted, key=lambda r: prefixes[r])):
            layout = _allocate(vcns, used, prefixes, order)
            if layout is not None:
                return layout
        if all(p == SMALLEST_PREFIX for p in prefixes.values()):
            break
    return {}
