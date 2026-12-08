"""Security Lists (optional), derived from the same rule matrix as the NSGs.

NSG references become subnet CIDRs (nsg 'workers' -> CIDR of subnet 'workers').
Stateful lists track connections, so only the "request" direction is needed.
Stateless lists do not: each rule gets a mirrored return rule, with the original
destination ports as source ports.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from . import rules as R
from .config import AccessConfig
from .model import OSN, Ref

# (direction, protocol, peer_type, peer, dst_min, dst_max, src_min, src_max, icmp_type, icmp_code, stateless)
SlKey = Tuple[str, str, str, str, Optional[int], Optional[int], Optional[int], Optional[int], Optional[int], Optional[int], bool]
SlRule = Tuple[SlKey, str]  # (key, description)

MAX_RULES_PER_DIRECTION = 200


def _flip(direction: str) -> str:
    return R.EGRESS if direction == R.INGRESS else R.INGRESS


def build(
    native: bool,
    access: AccessConfig,
    role_cidrs: Dict[str, str],
    osn_cidr: str,
    stateless: bool,
    roles: List[str],
) -> Dict[str, List[SlRule]]:
    """Return subnet role -> security list rules, for the given roles.

    role_cidrs must hold the CIDR of every subnet (created or reused) so rules
    can point at peers.
    """
    out: Dict[str, List[SlRule]] = {}
    for role, rule_list in R.build(native, access).items():
        if role not in roles:
            continue
        seen = set()
        rules: List[SlRule] = []

        def add(key: SlKey, desc: str) -> None:
            if key not in seen:
                seen.add(key)
                rules.append((key, desc))

        for rule in rule_list:
            if isinstance(rule.peer, Ref):
                peer_role = rule.peer.key
                if peer_role not in role_cidrs:
                    continue
                peer, peer_type = role_cidrs[peer_role], "CIDR_BLOCK"
            elif rule.peer == OSN:
                peer, peer_type = osn_cidr, "SERVICE_CIDR_BLOCK"
            else:
                peer, peer_type = rule.peer, "CIDR_BLOCK"
            add(
                (rule.direction, rule.protocol, peer_type, peer, rule.port_min, rule.port_max, None, None,
                 rule.icmp_type, rule.icmp_code, stateless),
                rule.description,
            )
            if stateless and rule.protocol != R.ICMP:
                add(
                    (_flip(rule.direction), rule.protocol, peer_type, peer, None, None, rule.port_min, rule.port_max,
                     None, None, True),
                    f"Retorno: {rule.description}",
                )
        out[role] = rules
    return out


def counts(rules: List[SlRule]) -> Tuple[int, int]:
    ingress = sum(1 for k, _ in rules if k[0] == R.INGRESS)
    return ingress, len(rules) - ingress
