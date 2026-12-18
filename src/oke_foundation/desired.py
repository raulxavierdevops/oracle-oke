"""Build the desired resource list from the configuration and the discovery inventory."""
from __future__ import annotations

import re
from typing import Dict, List

from . import config as C
from . import rules as R
from . import seclists as SL
from .discovery import resolve_kubernetes_version, select_image
from .model import Inventory, Ref, Resource

ANYWHERE = "0.0.0.0/0"
GATEWAYS = (
    ("internet_gateway", "igw"),
    ("nat_gateway", "nat"),
    ("service_gateway", "sgw"),
)


def _dns(text: str) -> str:
    label = re.sub(r"[^a-z0-9]", "", text.lower())
    if not label or not label[0].isalpha():
        label = "x" + label
    return label[:15]


def default_subnet_dns_label(role: str) -> str:
    return _dns(f"oke{role}")


def role_cidrs(cfg: C.Config, inv: Inventory) -> Dict[str, str]:
    """CIDR of every subnet role (created or reused)."""
    out = {r: inv.existing_subnets[r].attrs["cidr_block"] for r in cfg.reused_roles() if r in inv.existing_subnets}
    out.update({r: cfg.network.subnets[r].cidr for r in cfg.created_roles()})
    return out


def build(cfg: C.Config, inv: Inventory) -> List[Resource]:
    net = cfg.network
    sec = cfg.security
    comp = cfg.network_compartment
    created = cfg.created_roles()
    out: List[Resource] = []

    def name(suffix: str) -> str:
        return f"{cfg.deployment}-{suffix}"

    vcn = Ref("vcn", "main")

    # ---- VCN ------------------------------------------------------------
    if net.mode == "create":
        out.append(
            Resource(
                "vcn",
                "main",
                net.vcn_name or name("vcn"),
                {
                    "compartment_id": comp,
                    "cidr_blocks": list(net.vcn_cidrs),
                    "dns_label": net.vcn_dns_label or _dns(cfg.deployment),
                },
            )
        )
        dns_enabled = True
    else:
        out.append(Resource("vcn", "main", inv.vcn.name, managed=False, id=inv.vcn.id))
        dns_enabled = bool(inv.vcn.attrs.get("dns_label"))

    # ---- Gateways and route tables (only for subnets created here) ---------
    specs = {r: net.subnets[r] for r in created}
    has_public = any(s.public for s in specs.values())
    has_private = any(not s.public for s in specs.values())
    egress = cfg.access.workers_internet_egress
    needed = {"internet_gateway": has_public, "nat_gateway": egress and has_private, "service_gateway": has_private}

    for kind, key in GATEWAYS:
        if not needed[kind]:
            continue
        existing = inv.gateways.get(kind) if net.mode == "extend" else None
        if existing:
            out.append(Resource(kind, key, existing.name, managed=False, id=existing.id))
            continue
        attrs = {"compartment_id": comp, "vcn_id": vcn}
        if kind == "service_gateway":
            attrs["service_id"] = inv.osn["id"]
        out.append(Resource(kind, key, name(key), attrs))

    if has_public:
        out.append(
            Resource(
                "route_table",
                "public",
                name("rt-public"),
                {
                    "compartment_id": comp,
                    "vcn_id": vcn,
                    "rules": [_route(ANYWHERE, "CIDR_BLOCK", Ref("internet_gateway", "igw"), "Internet")],
                },
            )
        )
    if has_private:
        routes = []
        if egress:
            routes.append(_route(ANYWHERE, "CIDR_BLOCK", Ref("nat_gateway", "nat"), "Internet via NAT"))
        routes.append(
            _route(inv.osn["cidr_block"], "SERVICE_CIDR_BLOCK", Ref("service_gateway", "sgw"), "Oracle Services Network")
        )
        out.append(
            Resource("route_table", "private", name("rt-private"), {"compartment_id": comp, "vcn_id": vcn, "rules": routes})
        )

    # ---- Security lists ---------------------------------------------------
    # Created subnets never inherit the VCN default list (it allows SSH from
    # 0.0.0.0/0): they get either per-role lists or an empty list.
    sl_for = {}
    if created and sec.security_lists != "none":
        per_role = SL.build(
            cfg.is_native,
            cfg.access,
            role_cidrs(cfg, inv),
            inv.osn["cidr_block"],
            stateless=sec.security_lists == "stateless",
            roles=created,
        )
        for role, rules in per_role.items():
            out.append(
                Resource(
                    "security_list",
                    role,
                    name(f"sl-{role}"),
                    {"compartment_id": comp, "vcn_id": vcn, "rules": rules},
                )
            )
            sl_for[role] = Ref("security_list", role)
    elif created:
        out.append(Resource("security_list", "empty", name("sl-empty"), {"compartment_id": comp, "vcn_id": vcn, "rules": []}))
        sl_for = {role: Ref("security_list", "empty") for role in created}

    # ---- NSGs -------------------------------------------------------------
    if sec.nsgs:
        for key, rule_list in R.build(cfg.is_native, cfg.access).items():
            out.append(
                Resource("nsg", key, name(f"nsg-{key}"), {"compartment_id": comp, "vcn_id": vcn, "rules": rule_list})
            )

    # ---- Subnets ---------------------------------------------------------
    for role in cfg.roles():
        if role not in created:
            snap = inv.existing_subnets[role]
            out.append(Resource("subnet", role, snap.name, managed=False, id=snap.id))
            continue
        spec = net.subnets[role]
        out.append(
            Resource(
                "subnet",
                role,
                spec.name or name(f"sn-{role}"),
                {
                    "compartment_id": comp,
                    "vcn_id": vcn,
                    "cidr_block": spec.cidr,
                    "dns_label": (spec.dns_label or default_subnet_dns_label(role)) if dns_enabled else None,
                    "public": spec.public,
                    "route_table_id": Ref("route_table", "public" if spec.public else "private"),
                    "security_list_ids": [sl_for[role]],
                },
            )
        )

    # ---- Cluster and node pools -------------------------------------------
    if not cfg.cluster.enabled:
        return out

    cl = cfg.cluster
    version = resolve_kubernetes_version(cfg, inv)
    nsg = (lambda key: [Ref("nsg", key)]) if sec.nsgs else (lambda key: [])
    out.append(
        Resource(
            "cluster",
            "main",
            cfg.cluster_name,
            {
                "compartment_id": cfg.cluster_compartment,
                "vcn_id": vcn,
                "kubernetes_version": version,
                "type": cl.type,
                "cni_type": cfg.cni,
                "endpoint_subnet_id": Ref("subnet", "api"),
                "endpoint_public": cl.public_api_endpoint,
                "endpoint_nsg_ids": nsg(R.NSG_API),
                "lb_subnet_ids": [Ref("subnet", "lb")],
                "pods_cidr": None if cfg.is_native else cl.pods_cidr,
                "services_cidr": cl.services_cidr,
                "kms_key_id": cl.kms_key_ocid,
            },
        )
    )

    for pool_name, pool in cfg.node_pools.items():
        ads = _resolve_ads(pool.availability_domains, inv.availability_domains)
        image = pool.image_ocid or select_image(inv.node_images.get(version, []), version, pool.shape)
        attrs = {
            "compartment_id": cfg.cluster_compartment,
            "cluster_id": Ref("cluster", "main"),
            "kubernetes_version": version,
            "shape": pool.shape,
            "ocpus": pool.ocpus,
            "memory_gbs": pool.memory_gbs,
            "size": pool.size,
            "placement": [{"availability_domain": ad, "subnet_id": Ref("subnet", "workers")} for ad in ads],
            "nsg_ids": nsg(R.NSG_WORKERS),
            "cni_type": cfg.cni,
            "image_id": image,
            "image_explicit": bool(pool.image_ocid),
            "boot_volume_gbs": pool.boot_volume_gbs,
            "labels": dict(pool.labels),
            "ssh_public_key": pool.ssh_public_key,
            "disable_legacy_imds": pool.disable_legacy_imds,
        }
        if cfg.is_native:
            attrs.update(
                {
                    "pod_subnet_ids": [Ref("subnet", "pods")],
                    "pod_nsg_ids": nsg(R.NSG_PODS),
                    "max_pods_per_node": pool.max_pods_per_node,
                }
            )
        out.append(Resource("node_pool", pool_name, pool.name or f"{cfg.cluster_name}-{pool_name}", attrs))
    return out


def _route(destination: str, destination_type: str, target: Ref, description: str) -> dict:
    return {
        "destination": destination,
        "destination_type": destination_type,
        "network_entity_id": target,
        "description": description,
    }


def _resolve_ads(requested, available: List[str]) -> List[str]:
    if not requested:
        return list(available)
    return [available[a - 1] if isinstance(a, int) else a for a in requested]
