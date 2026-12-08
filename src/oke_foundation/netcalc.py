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
