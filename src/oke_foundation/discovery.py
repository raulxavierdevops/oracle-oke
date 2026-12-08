"""Discovery (read-only OCI lookups) and validations that depend on them."""
from __future__ import annotations

import re
from typing import Callable, List, Optional, Tuple

from . import config as C
from . import netcalc
from .gateway import CloudGateway
from .model import TAG_INSTANCE, TAG_KEY, Findings, Inventory

Log = Callable[[str], None]


def _noop(_: str) -> None:
    pass


def discover(cfg: C.Config, gw: CloudGateway, log: Log = _noop) -> Inventory:
    inv = Inventory()
    net = cfg.network

    log("Consultando o Service Gateway da região (Oracle Services Network)...")
    inv.osn = gw.get_osn_service()

    vcn_ids: List[str] = []
    if net.mode == "extend":
        log(f"Lendo a VCN existente {net.vcn_ocid}...")
        inv.vcn = gw.get_vcn(net.vcn_ocid)
        vcn_ids.append(inv.vcn.id)
        inv.gateways = gw.list_vcn_gateways(inv.vcn.compartment_id, inv.vcn.id)
        compartments = sorted({inv.vcn.compartment_id, cfg.network_compartment})
        inv.vcn_subnets = gw.list_vcn_subnets(compartments, inv.vcn.id)
        for role in cfg.reused_roles():
            inv.existing_subnets[role] = gw.get_subnet(net.existing_subnets[role])
    elif net.mode == "existing":
        log("Lendo as subnets existentes...")
        for role, ocid in net.existing_subnets.items():
            if role in cfg.roles():
                inv.existing_subnets[role] = gw.get_subnet(ocid)
        vcn_set = {s.attrs["vcn_id"] for s in inv.existing_subnets.values()}
        if len(vcn_set) == 1:
            inv.vcn = gw.get_vcn(vcn_set.pop())
            vcn_ids.append(inv.vcn.id)

    log("Procurando recursos já gerenciados por esta implantação...")
    seen = {}
    for snap in gw.find_managed(cfg.deployment, cfg.network_compartment, cfg.cluster_compartment, vcn_ids):
        addr = snap.tags.get(TAG_KEY)
        if not addr or addr.split(".", 1)[0] != snap.kind:
            # The VCN's default route table/security list inherit its tags (okef-key=vcn.main):
            # they are not ours to manage; the VCN removes them when it is deleted.
            continue
        if snap.tags.get(TAG_INSTANCE) != cfg.instance_id:
            inv.foreign.append(snap)
            continue
        if addr in seen:
            inv.duplicates.append(f"{addr}: {seen[addr]} e {snap.id}")
            continue
        seen[addr] = snap.id
        inv.managed[addr] = snap

    if cfg.cluster.enabled:
        log("Consultando versões do Kubernetes, ADs e imagens de node...")
        inv.kubernetes_versions = gw.kubernetes_versions()
        inv.availability_domains = gw.availability_domains()
        version = resolve_kubernetes_version(cfg, inv)
        if version and any(p.image_ocid is None for p in cfg.node_pools.values()):
            inv.node_images[version] = gw.node_images(version)
    return inv


# ---------------------------------------------------------------------------
def _version_tuple(v: str) -> Tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def resolve_kubernetes_version(cfg: C.Config, inv: Inventory) -> Optional[str]:
    """Explicit version, or the existing cluster's version, or the newest available."""
    if cfg.cluster.kubernetes_version != "latest":
        return cfg.cluster.kubernetes_version
    existing = inv.managed.get("cluster.main")
    if existing:
        return existing.attrs.get("kubernetes_version")
    if not inv.kubernetes_versions:
        return None
    return max(inv.kubernetes_versions, key=_version_tuple)


def select_image(images, version: str, shape: str) -> Optional[str]:
    """Newest OKE Oracle Linux image for the version and CPU architecture of the shape.

    Image names look like 'Oracle-Linux-8.10-2025.06.17-0-OKE-1.33.1-781'
    (variants add '-aarch64' or '-GPU').
    """
    want = re.compile(rf"-OKE-{re.escape(version.lstrip('v'))}(-|$)")
    arm = ".A1." in shape or ".A2." in shape or ".A4." in shape
    gpu = shape.startswith(("VM.GPU", "BM.GPU"))
    candidates = []
    for img in images:
        name = img["name"]
        if not want.search(name) or not name.startswith("Oracle-Linux"):
            continue
        if ("aarch64" in name) != arm or ("GPU" in name) != gpu:
            continue
        candidates.append(img)
    if not candidates:
        return None
    return max(candidates, key=lambda i: _version_tuple(i["name"]))["id"]


# ---------------------------------------------------------------------------
def validate_online(cfg: C.Config, inv: Inventory) -> Findings:
    f = Findings()
    net = cfg.network
    for dup in inv.duplicates:
        f.error(f"Recurso gerenciado duplicado ({dup}). Remova a duplicata manualmente antes de continuar")
    if inv.foreign:
        owners = sorted({s.tags.get(TAG_INSTANCE) or "(sem instance_id)" for s in inv.foreign})
        f.error(
            f"Já existem {len(inv.foreign)} recurso(s) da implantação '{cfg.deployment}' criados por outra "
            f"configuração (instance_id {', '.join(owners)}). Para não alterá-los nem removê-los, escolha outro "
            "'deployment'. Se a implantação é sua, use o mesmo instance_id do arquivo original"
        )

    if net.mode == "extend" and inv.vcn:
        vcn_cidrs = inv.vcn.attrs["cidr_blocks"]
        created = cfg.created_roles()
        new = {r: net.subnets[r].cidr for r in created}
        reused = {r: snap.attrs["cidr_block"] for r, snap in inv.existing_subnets.items()}
        C.validate_layout(f, cfg, vcn_cidrs, {**reused, **new})
        for role, snap in inv.existing_subnets.items():
            if snap.attrs["vcn_id"] != inv.vcn.id:
                f.error(f"subnet reaproveitada '{role}' ({snap.name}) não pertence à VCN {inv.vcn.name}")
        ours = {snap.id for addr, snap in inv.managed.items() if addr.startswith("subnet.")}
        ours |= {snap.id for snap in inv.existing_subnets.values()}
        for other in inv.vcn_subnets:
            if other.id in ours:
                continue
            for role, cidr in new.items():
                if netcalc.overlaps(cidr, other.attrs["cidr_block"]):
                    f.error(
                        f"subnet '{role}' ({cidr}) sobrepõe a subnet existente '{other.name}' "
                        f"({other.attrs['cidr_block']}) na VCN"
                    )
        taken = {o.attrs.get("dns_label"): o.name for o in inv.vcn_subnets if o.id not in ours}
        for role in new:
            label = net.subnets[role].dns_label or f"oke{role}"[:15]
            if label in taken:
                f.error(
                    f"DNS label '{label}' da subnet '{role}' já é usado pela subnet '{taken[label]}'; "
                    f"defina network.subnets.{role}.dns_label"
                )
        needs_igw = any(net.subnets[r].public for r in created)
        has_private = any(not net.subnets[r].public for r in created)
        required = []
        if has_private:
            required.append("service_gateway")
            if cfg.access.workers_internet_egress:
                required.append("nat_gateway")
        if needs_igw:
            required.append("internet_gateway")
        for kind in required:
            if kind not in inv.gateways and not net.create_missing_gateways:
                f.error(
                    f"A VCN não possui {kind.replace('_', ' ')} disponível. Crie-o ou defina "
                    "network.create_missing_gateways: true"
                )
        sgw = inv.gateways.get("service_gateway")
        if sgw and inv.osn and inv.osn["id"] not in sgw.attrs.get("service_ids", []):
            f.error(
                f"O Service Gateway '{sgw.name}' não está associado a '{inv.osn['cidr_block']}'. "
                "O OKE precisa de 'All Services in Oracle Services Network'"
            )
        if not inv.vcn.attrs.get("dns_label"):
            f.warn("A VCN não tem DNS label: as subnets serão criadas sem DNS label")

    for role, snap in inv.existing_subnets.items():
        if snap.attrs.get("availability_domain"):
            f.error(f"subnet '{role}' ({snap.name}) é específica de AD; o OKE exige subnets regionais")
        if role in ("workers", "pods") and snap.attrs.get("public"):
            f.warn(f"subnet '{role}' ({snap.name}) é pública; recomenda-se subnet privada")
    api = inv.existing_subnets.get("api")
    if api and cfg.cluster.enabled and cfg.cluster.public_api_endpoint and not api.attrs.get("public"):
        f.error("cluster.public_api_endpoint: true exige que a subnet 'api' seja pública")

    if net.mode == "existing":
        vcns = {s.attrs["vcn_id"] for s in inv.existing_subnets.values()}
        if len(vcns) > 1:
            f.error("As subnets informadas em network.existing_subnets pertencem a VCNs diferentes")
        elif inv.vcn:
            cidrs = {r: s.attrs["cidr_block"] for r, s in inv.existing_subnets.items()}
            C.validate_layout(f, cfg, inv.vcn.attrs["cidr_blocks"], cidrs)

    if cfg.cluster.enabled:
        version = resolve_kubernetes_version(cfg, inv)
        if not version:
            f.error("Não foi possível determinar uma versão do Kubernetes disponível na região")
        elif inv.kubernetes_versions and version not in inv.kubernetes_versions:
            existing = inv.managed.get("cluster.main")
            if not existing:
                f.error(
                    f"cluster.kubernetes_version {version} não está disponível. "
                    f"Disponíveis: {', '.join(sorted(inv.kubernetes_versions, key=_version_tuple))}"
                )
        for name, pool in cfg.node_pools.items():
            if pool.image_ocid is None and version:
                if not select_image(inv.node_images.get(version, []), version, pool.shape):
                    f.error(
                        f"node_pools.{name}: nenhuma imagem OKE encontrada para {version} e shape {pool.shape}; "
                        "informe image_ocid"
                    )
            for ad in pool.availability_domains:
                if isinstance(ad, int):
                    if not 1 <= ad <= len(inv.availability_domains):
                        f.error(f"node_pools.{name}.availability_domains: AD {ad} não existe na região")
                elif ad not in inv.availability_domains:
                    f.error(f"node_pools.{name}.availability_domains: AD '{ad}' não existe na região")

        existing = inv.managed.get("cluster.main")
        if existing and existing.attrs.get("cni_type") != cfg.cni:
            f.error(
                f"O cluster existente usa CNI {existing.attrs.get('cni_type')} e a configuração pede {cfg.cni}. "
                "O CNI não pode ser alterado depois da criação: crie um novo cluster (outro 'deployment')"
            )
    return f
