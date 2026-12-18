"""Execute a plan (apply) or remove every managed resource (destroy).

Resources are created one by one in dependency order and tagged as soon as they
are created. If a run fails half-way, running `apply` again picks up the
resources already created (found by tag) and continues from there.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from . import planner as P
from .config import Config
from .gateway import CloudGateway
from .model import KIND_ORDER, TAG_DEPLOYMENT, TAG_INSTANCE, TAG_KEY, Inventory, Resource, Snapshot

Log = Callable[[str], None]


def tags_for(cfg: Config, address: str) -> Dict[str, str]:
    tags = dict(cfg.freeform_tags)
    tags[TAG_DEPLOYMENT] = cfg.deployment
    tags[TAG_INSTANCE] = cfg.instance_id
    tags[TAG_KEY] = address
    return tags


def apply(plan: P.Plan, cfg: Config, inv: Inventory, gw: CloudGateway, log: Log) -> Dict[str, str]:
    desired = [a.resource for a in plan.actions if a.resource is not None]
    ids = P.known_ids(desired, inv)
    osn_cidr = (inv.osn or {}).get("cidr_block")
    pending_rules: List[P.Action] = []

    def flush_rules() -> None:
        resolve = P.make_resolver(ids, osn_cidr)
        for action in pending_rules:
            nsg_id = ids[action.address]
            current = action.snapshot.attrs.get("rules", []) if action.snapshot else []
            to_add, to_remove = P.rules_to_sync(action.resource.attrs["rules"], current, resolve)
            if to_remove:
                log(f"  ~ {action.address}: removendo {len(to_remove)} regra(s)")
                gw.remove_nsg_rules(nsg_id, to_remove)
            if to_add:
                log(f"  ~ {action.address}: adicionando {len(to_add)} regra(s)")
                gw.add_nsg_rules(nsg_id, to_add)
        pending_rules.clear()

    for action in plan.actions:
        if action.op in (P.NOOP, P.EXISTING):
            continue
        # NSG rules reference each other, so they are synced only after every NSG exists.
        if pending_rules and action.kind != "nsg":
            flush_rules()

        if action.op == P.CREATE:
            res = action.resource
            log(f"  + {action.address} ({res.name}) criando...")
            attrs = _attrs_for_api(res, ids)
            ids[action.address] = gw.create(res.kind, res.name, attrs, tags_for(cfg, action.address))
            log(f"    {ids[action.address]}")
            if res.kind == "nsg":
                pending_rules.append(action)
        elif action.op == P.UPDATE:
            if action.kind == "nsg":
                pending_rules.append(action)
            else:
                log(f"  ~ {action.address}: {'; '.join(action.changes)}")
                attrs = _attrs_for_api(action.resource, ids)
                attrs["name"] = action.resource.name
                if action.kind == "node_pool":
                    _node_pool_update_attrs(attrs, action)
                gw.update(action.kind, action.snapshot.id, attrs)
        elif action.op == P.DELETE:
            log(f"  - {action.address} ({action.name}) removendo...")
            if action.kind == "nsg" and action.snapshot.attrs.get("rules"):
                gw.remove_nsg_rules(action.snapshot.id, [rid for _, rid in action.snapshot.attrs["rules"]])
            gw.delete(action.kind, action.snapshot.id)
            ids.pop(action.address, None)

    if pending_rules:
        flush_rules()
    return ids


def _attrs_for_api(res: Resource, ids: Dict[str, str]) -> dict:
    attrs = {k: v for k, v in res.attrs.items() if not (res.kind == "nsg" and k == "rules")}
    return P.resolve_refs(attrs, ids)  # security list rules are tuples and pass through unchanged


# ---------------------------------------------------------------------------
def destroy_order(inv: Inventory) -> List[Snapshot]:
    return sorted(inv.managed.values(), key=lambda s: KIND_ORDER.index(s.kind), reverse=True)


def destroy(inv: Inventory, gw: CloudGateway, log: Log) -> None:
    ordered = destroy_order(inv)
    # NSGs referenced by rules of other NSGs cannot be deleted: empty them first.
    for snap in ordered:
        if snap.kind == "nsg" and snap.attrs.get("rules"):
            log(f"  ~ {snap.address}: removendo {len(snap.attrs['rules'])} regra(s)")
            gw.remove_nsg_rules(snap.id, [rid for _, rid in snap.attrs["rules"]])
    for snap in ordered:
        log(f"  - {snap.address} ({snap.name}) removendo...")
        gw.delete(snap.kind, snap.id)


def _node_pool_update_attrs(attrs: Dict[str, Any], action) -> None:
    """Keep what the user did not ask to change: the running image (unless the image
    was set explicitly or the shape changed, which may need another architecture)
    and the running boot volume size."""
    snap = action.snapshot.attrs
    attrs["cycle"] = P.CYCLE_NOTE in action.changes
    if not attrs.get("image_explicit") and attrs.get("shape") == snap.get("shape") and snap.get("image_id"):
        attrs["image_id"] = snap["image_id"]
    if not attrs.get("boot_volume_gbs"):
        attrs["boot_volume_gbs"] = snap.get("boot_volume_gbs")
    attrs["node_metadata"] = dict(snap.get("node_metadata") or {})  # keys we don't manage are kept
