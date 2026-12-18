"""Compare the desired resources with what exists and produce an ordered plan."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .model import KIND_ORDER, OSN, Findings, Inventory, Ref, Resource, Snapshot
from .rules import Peer, Rule

CREATE, UPDATE, DELETE, NOOP, EXISTING = "create", "update", "delete", "noop", "existing"
CYCLE_NOTE = "nodes substituídos gradualmente (1 extra por vez, nenhum indisponível)"


@dataclass
class Action:
    op: str
    address: str
    kind: str
    name: str
    resource: Optional[Resource] = None
    snapshot: Optional[Snapshot] = None
    changes: List[str] = field(default_factory=list)


@dataclass
class Plan:
    actions: List[Action]
    findings: Findings

    def count(self, op: str) -> int:
        return sum(1 for a in self.actions if a.op == op)

    @property
    def has_changes(self) -> bool:
        return any(a.op in (CREATE, UPDATE, DELETE) for a in self.actions)


def known_ids(desired: List[Resource], inv: Inventory) -> Dict[str, str]:
    ids = {addr: snap.id for addr, snap in inv.managed.items()}
    for r in desired:
        if not r.managed and r.id:
            ids[r.address] = r.id
    return ids


def make_resolver(ids: Dict[str, str], osn_cidr: Optional[str]) -> Callable[[Peer], str]:
    def resolve(peer: Peer) -> str:
        if isinstance(peer, Ref):
            return ids.get(peer.address, f"<novo:{peer.address}>")
        if peer == OSN:
            return osn_cidr or OSN
        return peer

    return resolve


def resolve_refs(value: Any, ids: Dict[str, str]) -> Any:
    """Replace every Ref by its OCID (raises KeyError if a dependency is missing)."""
    if isinstance(value, Ref):
        return ids[value.address]
    if isinstance(value, list):
        return [resolve_refs(v, ids) for v in value]
    if isinstance(value, dict):
        return {k: resolve_refs(v, ids) for k, v in value.items()}
    return value


def route_keys(routes: List[dict], resolve: Callable[[Peer], str]) -> set:
    return {(r["destination"], r["destination_type"], resolve(r["network_entity_id"])) for r in routes}


def _sort_key(kind: str) -> int:
    return KIND_ORDER.index(kind)


def make_plan(desired: List[Resource], inv: Inventory) -> Plan:
    findings = Findings()
    ids = known_ids(desired, inv)
    resolve = make_resolver(ids, (inv.osn or {}).get("cidr_block"))
    actions: List[Action] = []

    for r in sorted(desired, key=lambda x: _sort_key(x.kind)):
        if not r.managed:
            actions.append(Action(EXISTING, r.address, r.kind, r.name, resource=r))
            continue
        snap = inv.managed.get(r.address)
        if snap is None:
            actions.append(Action(CREATE, r.address, r.kind, r.name, resource=r, changes=_describe(r)))
            continue
        changes = _diff(r, snap, resolve, findings)
        op = UPDATE if changes else NOOP
        actions.append(Action(op, r.address, r.kind, r.name, resource=r, snapshot=snap, changes=changes))

    wanted = {r.address for r in desired}
    orphans = [s for addr, s in inv.managed.items() if addr not in wanted]
    for snap in sorted(orphans, key=lambda s: _sort_key(s.kind), reverse=True):
        actions.append(Action(DELETE, snap.address, snap.kind, snap.name, snapshot=snap))
    return Plan(actions, findings)


def _describe(r: Resource) -> List[str]:
    a = r.attrs
    if r.kind == "vcn":
        return [", ".join(a["cidr_blocks"])]
    if r.kind == "subnet":
        return [f"{a['cidr_block']} ({'pública' if a['public'] else 'privada'})"]
    if r.kind == "route_table":
        return [f"{len(a['rules'])} rota(s)"]
    if r.kind == "security_list":
        if not a["rules"]:
            return ["vazia (regras nos NSGs)"]
        stateless = any(k[-1] for k, _ in a["rules"])
        return [f"{len(a['rules'])} regra(s) {'stateless' if stateless else 'stateful'}"]
    if r.kind == "nsg":
        return [f"{len(a['rules'])} regra(s)"]
    if r.kind == "cluster":
        endpoint = "público" if a["endpoint_public"] else "privado"
        return [f"{a['type']}, {a['cni_type']}, {a['kubernetes_version']}, endpoint {endpoint}"]
    if r.kind == "node_pool":
        shape = a["shape"]
        if a.get("ocpus"):
            shape += f" ({a['ocpus']:g} OCPU, {a['memory_gbs']:g} GB)"
        return [f"{a['size']} x {shape} em {len(a['placement'])} AD(s)"]
    return []


def _diff(r: Resource, snap: Snapshot, resolve, findings: Findings) -> List[str]:
    a, s = r.attrs, snap.attrs
    if r.kind == "route_table":
        want = route_keys(a["rules"], resolve)
        have = set(map(tuple, s.get("rules", [])))
        if want != have:
            return [f"rotas: +{len(want - have)} -{len(have - want)}"]
    elif r.kind == "nsg":
        want = {rule.key(resolve) for rule in a["rules"]}
        have = {tuple(k) for k, _ in s.get("rules", [])}
        if want != have:
            return [f"regras: +{len(want - have)} -{len(have - want)}"]
    elif r.kind == "security_list":
        want = {k for k, _ in a["rules"]}
        have = {tuple(k) for k in s.get("rules", [])}
        if want != have:
            return [f"regras: +{len(want - have)} -{len(have - want)}"]
    elif r.kind == "subnet":
        if a["cidr_block"] != s.get("cidr_block"):
            findings.error(
                f"{r.address}: o CIDR mudou de {s.get('cidr_block')} para {a['cidr_block']}. "
                "CIDR de subnet não é alterado por esta ferramenta"
            )
        if a["public"] != s.get("public"):
            findings.error(
                f"{r.address}: a visibilidade (pública/privada) não pode ser alterada numa subnet existente"
            )
        changes = []
        if resolve(a["route_table_id"]) != s.get("route_table_id"):
            changes.append("route table")
        if sorted(resolve(x) for x in a["security_list_ids"]) != sorted(s.get("security_list_ids", [])):
            changes.append("security lists")
        if changes:
            return [f"associação: {', '.join(changes)}"]
    elif r.kind == "vcn":
        if sorted(a["cidr_blocks"]) != sorted(s.get("cidr_blocks", [])):
            findings.warn(f"{r.address}: CIDRs da VCN diferem da configuração; alteração não suportada, ignorada")
    elif r.kind == "cluster":
        if a["kubernetes_version"] != s.get("kubernetes_version"):
            findings.warn(
                f"{r.address}: versão em execução {s.get('kubernetes_version')} difere de {a['kubernetes_version']}; "
                "upgrade de cluster está fora do escopo desta ferramenta"
            )
    elif r.kind == "node_pool":
        changes = []
        if r.name != snap.name:
            changes.append(f"nome: {snap.name} -> {r.name}")
        if a["size"] != s.get("size"):
            changes.append(f"size: {s.get('size')} -> {a['size']}")
        node_changes = _node_pool_changes(a, s)
        if a.get("max_pods_per_node") and s.get("max_pods_per_node") and a["max_pods_per_node"] != s["max_pods_per_node"]:
            findings.error(
                f"{r.address}: max_pods_per_node não pode ser alterado ({s['max_pods_per_node']} -> "
                f"{a['max_pods_per_node']}); crie um novo node pool com o valor desejado e remova o antigo"
            )
        if a["kubernetes_version"] != s.get("kubernetes_version"):
            findings.warn(
                f"{r.address}: versão dos nodes {s.get('kubernetes_version')} difere de {a['kubernetes_version']}; "
                "upgrade está fora do escopo desta ferramenta"
            )
        if node_changes:
            changes += node_changes + [CYCLE_NOTE]
        return changes
    return []


def _num(v):
    return None if v is None else float(v)


def _node_pool_changes(a: dict, s: dict) -> List[str]:
    """Changes that only apply to new nodes, so they require cycling the pool."""
    changes = []
    shape_changed = a["shape"] != s.get("shape")
    if shape_changed:
        changes.append(f"shape: {s.get('shape')} -> {a['shape']}")
    if a.get("ocpus") and (_num(a["ocpus"]), _num(a["memory_gbs"])) != (_num(s.get("ocpus")), _num(s.get("memory_gbs"))):
        changes.append(
            f"recursos: {s.get('ocpus')} OCPU/{s.get('memory_gbs')} GB -> {a['ocpus']:g} OCPU/{a['memory_gbs']:g} GB"
        )
    if a.get("image_explicit") and a["image_id"] != s.get("image_id"):
        changes.append("imagem")
    if a.get("boot_volume_gbs") and a["boot_volume_gbs"] != s.get("boot_volume_gbs"):
        changes.append(f"boot volume: {s.get('boot_volume_gbs')} -> {a['boot_volume_gbs']} GB")
    if (a.get("labels") or {}) != (s.get("labels") or {}):
        changes.append("labels")
    if (a.get("ssh_public_key") or "").strip() != (s.get("ssh_public_key") or "").strip():
        changes.append("chave SSH")
    if "node_metadata" in s:
        legacy_off = (s["node_metadata"] or {}).get("areLegacyImdsEndpointsDisabled") == "true"
        if a.get("disable_legacy_imds", True) != legacy_off:
            changes.append("IMDSv1: " + ("desativar (somente IMDSv2)" if a.get("disable_legacy_imds", True) else "reativar"))
    want_ads = sorted(p["availability_domain"] for p in a["placement"])
    if s.get("ads") is not None and want_ads != sorted(s["ads"]):
        changes.append(f"ADs: {len(s['ads'])} -> {len(want_ads)}")
    return changes


def rules_to_sync(rules: List[Rule], snap_rules, resolve):
    """(to_add [(key, description)], to_remove [rule_id]) for an NSG."""
    want = {}
    for rule in rules:
        want.setdefault(rule.key(resolve), rule.description)
    have = {tuple(k): rid for k, rid in (snap_rules or [])}
    to_add = [(k, desc) for k, desc in want.items() if k not in have]
    to_remove = [rid for k, rid in have.items() if k not in want]
    return to_add, to_remove
