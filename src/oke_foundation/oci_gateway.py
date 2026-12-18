"""CloudGateway implemented with the OCI Python SDK."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import oci
from oci.container_engine import models as ce
from oci.core import models as core

from .gateway import CloudGateway
from .model import TAG_DEPLOYMENT, OkeFoundationError, Snapshot
from .rules import ICMP, INGRESS, TCP, UDP, RuleKey

NETWORK_WAIT = {"max_wait_seconds": 900, "max_interval_seconds": 10}
OKE_WAIT = {"max_wait_seconds": 3600, "max_interval_seconds": 30}
NSG_RULES_PER_CALL = 25
LIVE = {"AVAILABLE", "PROVISIONING", "ACTIVE", "CREATING", "UPDATING", "NEEDS_ATTENTION"}


def _retry():
    return oci.retry.DEFAULT_RETRY_STRATEGY


def _list_all(fn, *args, **kwargs) -> list:
    return oci.pagination.list_call_get_all_results(fn, *args, retry_strategy=_retry(), **kwargs).data


def _wr_resource_id(work_request, entity_type: str) -> str:
    for res in work_request.resources or []:
        if (res.entity_type or "").lower() == entity_type and (res.action_type or "").upper() == "CREATED":
            return res.identifier
    raise OkeFoundationError(f"Work request {work_request.id} não retornou o OCID do {entity_type}")


class OciGateway(CloudGateway):
    def __init__(self, oci_config: dict, signer=None, tenancy_id: Optional[str] = None):
        kwargs = {"config": oci_config, "retry_strategy": _retry()}
        if signer is not None:
            kwargs["signer"] = signer
        self.region = oci_config["region"]
        self.tenancy_id = tenancy_id or oci_config.get("tenancy")
        self.vn = oci.core.VirtualNetworkClient(**kwargs)
        self.ce = oci.container_engine.ContainerEngineClient(**kwargs)
        self.identity = oci.identity.IdentityClient(**kwargs)
        self.limits = oci.limits.LimitsClient(**kwargs)
        self.vn_ops = oci.core.VirtualNetworkClientCompositeOperations(self.vn)
        self.ce_ops = oci.container_engine.ContainerEngineClientCompositeOperations(self.ce)

    def describe_target(self) -> Optional[str]:
        return f"região {self.region}"

    def limit_definitions(self, service: str) -> Dict[str, dict]:
        defs = _list_all(self.limits.list_limit_definitions, self.tenancy_id, service_name=service)
        return {
            d.name: {"scope": d.scope_type, "availability": bool(d.is_resource_availability_supported)}
            for d in defs
            if not d.is_deprecated
        }

    def limit_available(self, service: str, name: str, availability_domain: Optional[str]) -> Optional[float]:
        kwargs = {"availability_domain": availability_domain} if availability_domain else {}
        try:
            data = self.limits.get_resource_availability(
                service, name, self.tenancy_id, retry_strategy=_retry(), **kwargs
            ).data
            if data.fractional_availability is not None:
                return float(data.fractional_availability)
            if data.available is not None:
                return float(data.available)
        except oci.exceptions.ServiceError:
            pass  # availability not supported for this limit: fall back to the limit value
        values = _list_all(self.limits.list_limit_values, self.tenancy_id, service, name=name, **kwargs)
        return float(values[0].value) if values and values[0].value is not None else None

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------
    @staticmethod
    def _snap(kind: str, obj, attrs: Optional[Dict[str, Any]] = None) -> Snapshot:
        return Snapshot(
            kind=kind,
            id=obj.id,
            name=getattr(obj, "display_name", None) or getattr(obj, "name", None) or obj.id,
            attrs=attrs or {},
            tags=dict(obj.freeform_tags or {}),
            compartment_id=obj.compartment_id,
        )

    def _vcn_snap(self, v) -> Snapshot:
        return self._snap("vcn", v, {"cidr_blocks": list(v.cidr_blocks or [v.cidr_block]), "dns_label": v.dns_label})

    def _subnet_snap(self, s) -> Snapshot:
        return self._snap(
            "subnet",
            s,
            {
                "cidr_block": s.cidr_block,
                "vcn_id": s.vcn_id,
                "public": not s.prohibit_public_ip_on_vnic,
                "dns_label": s.dns_label,
                "availability_domain": s.availability_domain,
                "route_table_id": s.route_table_id,
                "security_list_ids": list(s.security_list_ids or []),
            },
        )

    def _nsg_rules(self, nsg_id: str) -> List[Tuple[RuleKey, str]]:
        rules = _list_all(self.vn.list_network_security_group_security_rules, nsg_id)
        return [(rule_key_from_sdk(r), r.id) for r in rules]

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def get_osn_service(self) -> Dict[str, str]:
        for svc in _list_all(self.vn.list_services):
            cidr = svc.cidr_block or ""
            if cidr.startswith("all-") and cidr.endswith("-services-in-oracle-services-network"):
                return {"id": svc.id, "cidr_block": cidr}
        raise OkeFoundationError("Serviço 'All Services in Oracle Services Network' não encontrado na região")

    def get_vcn(self, vcn_id: str) -> Snapshot:
        return self._vcn_snap(self.vn.get_vcn(vcn_id, retry_strategy=_retry()).data)

    def get_subnet(self, subnet_id: str) -> Snapshot:
        return self._subnet_snap(self.vn.get_subnet(subnet_id, retry_strategy=_retry()).data)

    def list_vcn_gateways(self, compartment_id: str, vcn_id: str) -> Dict[str, Snapshot]:
        found: Dict[str, Snapshot] = {}
        listers = {
            "internet_gateway": self.vn.list_internet_gateways,
            "nat_gateway": self.vn.list_nat_gateways,
            "service_gateway": self.vn.list_service_gateways,
        }
        for kind, fn in listers.items():
            for g in _list_all(fn, compartment_id, vcn_id=vcn_id):
                if g.lifecycle_state != "AVAILABLE":
                    continue
                attrs = {}
                if kind == "service_gateway":
                    attrs["service_ids"] = [s.service_id for s in g.services or []]
                if kind == "internet_gateway" and g.is_enabled is False:
                    continue
                found[kind] = self._snap(kind, g, attrs)
                break
        return found

    def list_vcn_subnets(self, compartment_ids: Sequence[str], vcn_id: str) -> List[Snapshot]:
        out = []
        for comp in compartment_ids:
            for s in _list_all(self.vn.list_subnets, comp, vcn_id=vcn_id):
                if s.lifecycle_state in LIVE:
                    out.append(self._subnet_snap(s))
        return out

    def find_managed(self, deployment, network_compartment, cluster_compartment, vcn_ids) -> List[Snapshot]:
        def mine(obj) -> bool:
            return (obj.freeform_tags or {}).get(TAG_DEPLOYMENT) == deployment and obj.lifecycle_state in LIVE

        out: List[Snapshot] = []
        vcns = set(vcn_ids)
        for v in _list_all(self.vn.list_vcns, network_compartment):
            if mine(v):
                out.append(self._vcn_snap(v))
                vcns.add(v.id)

        for vcn_id in sorted(vcns):
            comp = network_compartment
            for g in _list_all(self.vn.list_internet_gateways, comp, vcn_id=vcn_id):
                if mine(g):
                    out.append(self._snap("internet_gateway", g))
            for g in _list_all(self.vn.list_nat_gateways, comp, vcn_id=vcn_id):
                if mine(g):
                    out.append(self._snap("nat_gateway", g))
            for g in _list_all(self.vn.list_service_gateways, comp, vcn_id=vcn_id):
                if mine(g):
                    out.append(self._snap("service_gateway", g, {"service_ids": [s.service_id for s in g.services]}))
            for rt in _list_all(self.vn.list_route_tables, comp, vcn_id=vcn_id):
                if mine(rt):
                    rules = [(r.destination, r.destination_type, r.network_entity_id) for r in rt.route_rules or []]
                    out.append(self._snap("route_table", rt, {"rules": rules}))
            for sl in _list_all(self.vn.list_security_lists, comp, vcn_id=vcn_id):
                if mine(sl):
                    out.append(self._snap("security_list", sl, {"rules": sl_keys_from_sdk(sl)}))
            for nsg in _list_all(self.vn.list_network_security_groups, compartment_id=comp, vcn_id=vcn_id):
                if mine(nsg):
                    out.append(self._snap("nsg", nsg, {"rules": self._nsg_rules(nsg.id)}))
            for s in _list_all(self.vn.list_subnets, comp, vcn_id=vcn_id):
                if mine(s):
                    out.append(self._subnet_snap(s))

        for c in _list_all(self.ce.list_clusters, cluster_compartment):
            if not mine(c):
                continue
            cni = (c.cluster_pod_network_options or [None])[0]
            out.append(
                self._snap(
                    "cluster",
                    c,
                    {
                        "cni_type": cni.cni_type if cni else "FLANNEL_OVERLAY",
                        "kubernetes_version": c.kubernetes_version,
                        "vcn_id": c.vcn_id,
                    },
                )
            )
            for np in _list_all(self.ce.list_node_pools, cluster_compartment, cluster_id=c.id):
                if mine(np):
                    # The summary has no node_metadata (IMDS setting): read the full node pool.
                    full = self.ce.get_node_pool(np.id, retry_strategy=_retry()).data
                    out.append(self._snap("node_pool", full, node_pool_attrs(full, c.id)))
        return out

    def list_compartments(self) -> List[Dict[str, str]]:
        comps = _list_all(
            self.identity.list_compartments,
            self.tenancy_id,
            compartment_id_in_subtree=True,
            access_level="ACCESSIBLE",
            lifecycle_state="ACTIVE",
        )
        by_id = {c.id: c for c in comps}

        def path(c) -> str:
            parts = [c.name]
            parent = by_id.get(c.compartment_id)
            while parent is not None:
                parts.append(parent.name)
                parent = by_id.get(parent.compartment_id)
            return "/".join(reversed(parts))

        return sorted(({"name": c.name, "id": c.id, "path": path(c)} for c in comps), key=lambda c: c["path"].lower())

    def list_vcns(self, compartment_id: str) -> List[Snapshot]:
        return [self._vcn_snap(v) for v in _list_all(self.vn.list_vcns, compartment_id) if v.lifecycle_state == "AVAILABLE"]

    def node_shapes(self) -> List[str]:
        return list(self.ce.get_node_pool_options("all", retry_strategy=_retry()).data.shapes or [])

    def kubernetes_versions(self) -> List[str]:
        return list(self.ce.get_cluster_options("all", retry_strategy=_retry()).data.kubernetes_versions or [])

    def node_images(self, kubernetes_version: str) -> List[Dict[str, str]]:
        opts = self.ce.get_node_pool_options("all", retry_strategy=_retry()).data
        return [
            {"name": s.source_name, "id": s.image_id}
            for s in opts.sources or []
            if getattr(s, "source_type", None) == "IMAGE"
        ]

    def availability_domains(self) -> List[str]:
        ads = _list_all(self.identity.list_availability_domains, self.tenancy_id)
        return sorted(ad.name for ad in ads)

    # ------------------------------------------------------------------
    # Mutation
    # ------------------------------------------------------------------
    def create(self, kind: str, name: str, attrs: Dict[str, Any], tags: Dict[str, str]) -> str:
        a = attrs
        common = {"compartment_id": a["compartment_id"], "display_name": name, "freeform_tags": tags}
        wait = {"wait_for_states": ["AVAILABLE"], "waiter_kwargs": NETWORK_WAIT}

        if kind == "vcn":
            d = core.CreateVcnDetails(cidr_blocks=a["cidr_blocks"], dns_label=a["dns_label"], **common)
            return self.vn_ops.create_vcn_and_wait_for_state(d, **wait).data.id
        if kind == "internet_gateway":
            d = core.CreateInternetGatewayDetails(vcn_id=a["vcn_id"], is_enabled=True, **common)
            return self.vn_ops.create_internet_gateway_and_wait_for_state(d, **wait).data.id
        if kind == "nat_gateway":
            d = core.CreateNatGatewayDetails(vcn_id=a["vcn_id"], **common)
            return self.vn_ops.create_nat_gateway_and_wait_for_state(d, **wait).data.id
        if kind == "service_gateway":
            d = core.CreateServiceGatewayDetails(
                vcn_id=a["vcn_id"], services=[core.ServiceIdRequestDetails(service_id=a["service_id"])], **common
            )
            return self.vn_ops.create_service_gateway_and_wait_for_state(d, **wait).data.id
        if kind == "route_table":
            d = core.CreateRouteTableDetails(vcn_id=a["vcn_id"], route_rules=_route_rules(a["rules"]), **common)
            return self.vn_ops.create_route_table_and_wait_for_state(d, **wait).data.id
        if kind == "security_list":
            ingress, egress = sl_rules_to_sdk(a["rules"])
            d = core.CreateSecurityListDetails(
                vcn_id=a["vcn_id"], ingress_security_rules=ingress, egress_security_rules=egress, **common
            )
            return self.vn_ops.create_security_list_and_wait_for_state(d, **wait).data.id
        if kind == "nsg":
            d = core.CreateNetworkSecurityGroupDetails(vcn_id=a["vcn_id"], **common)
            return self.vn_ops.create_network_security_group_and_wait_for_state(d, **wait).data.id
        if kind == "subnet":
            d = core.CreateSubnetDetails(
                vcn_id=a["vcn_id"],
                cidr_block=a["cidr_block"],
                dns_label=a["dns_label"],
                prohibit_public_ip_on_vnic=not a["public"],
                route_table_id=a["route_table_id"],
                security_list_ids=a["security_list_ids"],
                **common,
            )
            return self.vn_ops.create_subnet_and_wait_for_state(d, **wait).data.id
        if kind == "cluster":
            return self._create_cluster(name, a, tags)
        if kind == "node_pool":
            return self._create_node_pool(name, a, tags)
        raise OkeFoundationError(f"Tipo de recurso não suportado: {kind}")

    def _create_cluster(self, name: str, a: Dict[str, Any], tags: Dict[str, str]) -> str:
        if a["cni_type"] == "OCI_VCN_IP_NATIVE":
            pod_net = ce.OciVcnIpNativeClusterPodNetworkOptionDetails(cni_type="OCI_VCN_IP_NATIVE")
        else:
            pod_net = ce.FlannelOverlayClusterPodNetworkOptionDetails(cni_type="FLANNEL_OVERLAY")
        d = ce.CreateClusterDetails(
            name=name,
            compartment_id=a["compartment_id"],
            vcn_id=a["vcn_id"],
            kubernetes_version=a["kubernetes_version"],
            type=a["type"],
            kms_key_id=a["kms_key_id"],
            freeform_tags=tags,
            cluster_pod_network_options=[pod_net],
            endpoint_config=ce.CreateClusterEndpointConfigDetails(
                subnet_id=a["endpoint_subnet_id"],
                is_public_ip_enabled=a["endpoint_public"],
                nsg_ids=a["endpoint_nsg_ids"] or None,
            ),
            options=ce.ClusterCreateOptions(
                service_lb_subnet_ids=a["lb_subnet_ids"],
                kubernetes_network_config=ce.KubernetesNetworkConfig(
                    pods_cidr=a["pods_cidr"], services_cidr=a["services_cidr"]
                ),
            ),
        )
        wr = self.ce_ops.create_cluster_and_wait_for_state(
            d, wait_for_states=["SUCCEEDED", "FAILED", "CANCELED"], waiter_kwargs=OKE_WAIT
        ).data
        _check_wr(wr, "cluster")
        return _wr_resource_id(wr, "cluster")

    def _create_node_pool(self, name: str, a: Dict[str, Any], tags: Dict[str, str]) -> str:
        if a["cni_type"] == "OCI_VCN_IP_NATIVE":
            pod_net = ce.OciVcnIpNativeNodePoolPodNetworkOptionDetails(
                cni_type="OCI_VCN_IP_NATIVE",
                pod_subnet_ids=a["pod_subnet_ids"],
                pod_nsg_ids=a["pod_nsg_ids"] or None,
                max_pods_per_node=a["max_pods_per_node"],
            )
        else:
            pod_net = ce.FlannelOverlayNodePoolPodNetworkOptionDetails(cni_type="FLANNEL_OVERLAY")
        shape_config = None
        if a.get("ocpus"):
            shape_config = ce.CreateNodeShapeConfigDetails(ocpus=a["ocpus"], memory_in_gbs=a["memory_gbs"])
        d = ce.CreateNodePoolDetails(
            compartment_id=a["compartment_id"],
            cluster_id=a["cluster_id"],
            name=name,
            kubernetes_version=a["kubernetes_version"],
            node_shape=a["shape"],
            node_shape_config=shape_config,
            node_source_details=ce.NodeSourceViaImageDetails(
                source_type="IMAGE", image_id=a["image_id"], boot_volume_size_in_gbs=a["boot_volume_gbs"]
            ),
            node_config_details=ce.CreateNodePoolNodeConfigDetails(
                size=a["size"],
                placement_configs=[
                    ce.NodePoolPlacementConfigDetails(availability_domain=p["availability_domain"], subnet_id=p["subnet_id"])
                    for p in a["placement"]
                ],
                nsg_ids=a["nsg_ids"] or None,
                node_pool_pod_network_option_details=pod_net,
                freeform_tags=tags,
            ),
            initial_node_labels=[ce.KeyValue(key=k, value=v) for k, v in a["labels"].items()] or None,
            node_metadata=imds_metadata({}, a.get("disable_legacy_imds", True)) or None,
            ssh_public_key=a["ssh_public_key"],
            freeform_tags=tags,
        )
        wr = self.ce_ops.create_node_pool_and_wait_for_state(
            d, wait_for_states=["SUCCEEDED", "FAILED", "CANCELED"], waiter_kwargs=OKE_WAIT
        ).data
        _check_wr(wr, "node pool")
        return _wr_resource_id(wr, "nodepool")

    def update(self, kind: str, resource_id: str, attrs: Dict[str, Any]) -> None:
        if kind == "route_table":
            self.vn_ops.update_route_table_and_wait_for_state(
                resource_id,
                core.UpdateRouteTableDetails(route_rules=_route_rules(attrs["rules"])),
                wait_for_states=["AVAILABLE"],
                waiter_kwargs=NETWORK_WAIT,
            )
        elif kind == "security_list":
            ingress, egress = sl_rules_to_sdk(attrs["rules"])
            self.vn_ops.update_security_list_and_wait_for_state(
                resource_id,
                core.UpdateSecurityListDetails(ingress_security_rules=ingress, egress_security_rules=egress),
                wait_for_states=["AVAILABLE"],
                waiter_kwargs=NETWORK_WAIT,
            )
        elif kind == "subnet":
            self.vn_ops.update_subnet_and_wait_for_state(
                resource_id,
                core.UpdateSubnetDetails(
                    route_table_id=attrs["route_table_id"], security_list_ids=attrs["security_list_ids"]
                ),
                wait_for_states=["AVAILABLE"],
                waiter_kwargs=NETWORK_WAIT,
            )
        elif kind == "node_pool":
            wr = self.ce_ops.update_node_pool_and_wait_for_state(
                resource_id,
                node_pool_update_details(attrs),
                wait_for_states=["SUCCEEDED", "FAILED", "CANCELED"],
                waiter_kwargs=OKE_WAIT,
            ).data
            _check_wr(wr, "node pool")
        else:
            raise OkeFoundationError(f"Atualização não suportada para {kind}")

    def delete(self, kind: str, resource_id: str) -> None:
        gone = {"wait_for_states": ["TERMINATED"], "waiter_kwargs": NETWORK_WAIT}
        ops = self.vn_ops
        if kind == "vcn":
            ops.delete_vcn_and_wait_for_state(resource_id, **gone)
        elif kind == "internet_gateway":
            ops.delete_internet_gateway_and_wait_for_state(resource_id, **gone)
        elif kind == "nat_gateway":
            ops.delete_nat_gateway_and_wait_for_state(resource_id, **gone)
        elif kind == "service_gateway":
            ops.delete_service_gateway_and_wait_for_state(resource_id, **gone)
        elif kind == "route_table":
            ops.delete_route_table_and_wait_for_state(resource_id, **gone)
        elif kind == "security_list":
            ops.delete_security_list_and_wait_for_state(resource_id, **gone)
        elif kind == "nsg":
            ops.delete_network_security_group_and_wait_for_state(resource_id, **gone)
        elif kind == "subnet":
            ops.delete_subnet_and_wait_for_state(resource_id, **gone)
        elif kind == "cluster":
            wr = self.ce_ops.delete_cluster_and_wait_for_state(
                resource_id, wait_for_states=["SUCCEEDED", "FAILED", "CANCELED"], waiter_kwargs=OKE_WAIT
            ).data
            _check_wr(wr, "remoção do cluster")
        elif kind == "node_pool":
            wr = self.ce_ops.delete_node_pool_and_wait_for_state(
                resource_id, wait_for_states=["SUCCEEDED", "FAILED", "CANCELED"], waiter_kwargs=OKE_WAIT
            ).data
            _check_wr(wr, "remoção do node pool")
        else:
            raise OkeFoundationError(f"Remoção não suportada para {kind}")

    def add_nsg_rules(self, nsg_id: str, rules: List[Tuple[RuleKey, str]]) -> None:
        details = [rule_to_sdk(key, desc) for key, desc in rules]
        for i in range(0, len(details), NSG_RULES_PER_CALL):
            self.vn.add_network_security_group_security_rules(
                nsg_id,
                core.AddNetworkSecurityGroupSecurityRulesDetails(security_rules=details[i : i + NSG_RULES_PER_CALL]),
                retry_strategy=_retry(),
            )

    def remove_nsg_rules(self, nsg_id: str, rule_ids: List[str]) -> None:
        for i in range(0, len(rule_ids), NSG_RULES_PER_CALL):
            self.vn.remove_network_security_group_security_rules(
                nsg_id,
                core.RemoveNetworkSecurityGroupSecurityRulesDetails(security_rule_ids=rule_ids[i : i + NSG_RULES_PER_CALL]),
                retry_strategy=_retry(),
            )


# ---------------------------------------------------------------------------
def _check_wr(wr, what: str) -> None:
    if wr.status != "SUCCEEDED":
        raise OkeFoundationError(f"Operação de {what} terminou com status {wr.status} (work request {wr.id})")


def _route_rules(rules: List[dict]) -> list:
    return [
        core.RouteRule(
            destination=r["destination"],
            destination_type=r["destination_type"],
            network_entity_id=r["network_entity_id"],
            description=r.get("description"),
        )
        for r in rules
    ]


def _port_range(opts) -> Tuple[Optional[int], Optional[int]]:
    if opts is None or opts.destination_port_range is None:
        return None, None
    return opts.destination_port_range.min, opts.destination_port_range.max


def node_pool_attrs(np, cluster_id: str) -> Dict[str, Any]:
    """Canonical snapshot attributes of a node pool (see planner._diff)."""
    ncd = np.node_config_details
    shape_cfg = np.node_shape_config
    src = np.node_source_details
    pod_net = getattr(ncd, "node_pool_pod_network_option_details", None) if ncd else None
    return {
        "cluster_id": cluster_id,
        "kubernetes_version": np.kubernetes_version,
        "size": ncd.size if ncd else None,
        "shape": np.node_shape,
        "ocpus": shape_cfg.ocpus if shape_cfg else None,
        "memory_gbs": shape_cfg.memory_in_gbs if shape_cfg else None,
        "image_id": getattr(src, "image_id", None) or np.node_image_id,
        "boot_volume_gbs": getattr(src, "boot_volume_size_in_gbs", None),
        "labels": {kv.key: kv.value for kv in (np.initial_node_labels or [])},
        "ads": sorted(p.availability_domain for p in ((ncd.placement_configs if ncd else None) or [])),
        "ssh_public_key": np.ssh_public_key,
        "max_pods_per_node": getattr(pod_net, "max_pods_per_node", None),
        "node_metadata": dict(getattr(np, "node_metadata", None) or {}),
    }


IMDS_KEY = "areLegacyImdsEndpointsDisabled"


def imds_metadata(current: Dict[str, str], disable_legacy: bool) -> Dict[str, str]:
    """Node metadata with the legacy IMDS endpoints (IMDSv1) turned off or back on.
    Other keys already on the node pool are kept."""
    out = {k: v for k, v in (current or {}).items() if k != IMDS_KEY}
    if disable_legacy:
        out[IMDS_KEY] = "true"
    return out


def node_pool_update_details(a: Dict[str, Any]) -> "ce.UpdateNodePoolDetails":
    """Name and size always; with a['cycle'], the node configuration too, replacing
    nodes one at a time (one extra node during the swap, none unavailable)."""
    if not a.get("cycle"):
        return ce.UpdateNodePoolDetails(
            name=a.get("name"), node_config_details=ce.UpdateNodePoolNodeConfigDetails(size=a["size"])
        )
    shape_config = None
    if a.get("ocpus"):
        shape_config = ce.UpdateNodeShapeConfigDetails(ocpus=a["ocpus"], memory_in_gbs=a["memory_gbs"])
    return ce.UpdateNodePoolDetails(
        name=a.get("name"),
        node_shape=a["shape"],
        node_shape_config=shape_config,
        node_source_details=ce.NodeSourceViaImageDetails(
            source_type="IMAGE", image_id=a["image_id"], boot_volume_size_in_gbs=a.get("boot_volume_gbs")
        ),
        initial_node_labels=[ce.KeyValue(key=k, value=v) for k, v in (a.get("labels") or {}).items()],
        ssh_public_key=a.get("ssh_public_key") or "",
        node_metadata=imds_metadata(a.get("node_metadata") or {}, a.get("disable_legacy_imds", True)),
        node_config_details=ce.UpdateNodePoolNodeConfigDetails(
            size=a["size"],
            placement_configs=[
                ce.NodePoolPlacementConfigDetails(availability_domain=p["availability_domain"], subnet_id=p["subnet_id"])
                for p in a["placement"]
            ],
        ),
        node_pool_cycling_details=ce.NodePoolCyclingDetails(
            is_node_cycling_enabled=True, maximum_surge="1", maximum_unavailable="0"
        ),
    )


def rule_key_from_sdk(r) -> RuleKey:
    ingress = r.direction == INGRESS
    peer_type = r.source_type if ingress else r.destination_type
    peer = r.source if ingress else r.destination
    pmin, pmax = _port_range(r.tcp_options or r.udp_options)
    itype = r.icmp_options.type if r.icmp_options else None
    icode = r.icmp_options.code if r.icmp_options else None
    return (r.direction, r.protocol, peer_type, peer, pmin, pmax, itype, icode)


def rule_to_sdk(key: RuleKey, description: str):
    direction, protocol, peer_type, peer, pmin, pmax, itype, icode = key
    d = core.AddSecurityRuleDetails(direction=direction, protocol=protocol, is_stateless=False, description=description)
    if direction == INGRESS:
        d.source, d.source_type = peer, peer_type
    else:
        d.destination, d.destination_type = peer, peer_type
    if pmin is not None:
        rng = core.PortRange(min=pmin, max=pmax)
        if protocol == TCP:
            d.tcp_options = core.TcpOptions(destination_port_range=rng)
        elif protocol == UDP:
            d.udp_options = core.UdpOptions(destination_port_range=rng)
    if protocol == ICMP and itype is not None:
        d.icmp_options = core.IcmpOptions(type=itype, code=icode)
    return d


# ---------------------------------------------------------------------------
# Security lists
# ---------------------------------------------------------------------------
def _range(lo, hi):
    return core.PortRange(min=lo, max=hi) if lo is not None else None


def sl_rules_to_sdk(rules) -> Tuple[list, list]:
    ingress, egress = [], []
    for key, desc in rules:
        direction, protocol, peer_type, peer, dmin, dmax, smin, smax, itype, icode, stateless = key
        opts = {}
        if protocol in (TCP, UDP) and (dmin is not None or smin is not None):
            cls = core.TcpOptions if protocol == TCP else core.UdpOptions
            opts["tcp_options" if protocol == TCP else "udp_options"] = cls(
                destination_port_range=_range(dmin, dmax), source_port_range=_range(smin, smax)
            )
        if protocol == ICMP and itype is not None:
            opts["icmp_options"] = core.IcmpOptions(type=itype, code=icode)
        if direction == INGRESS:
            ingress.append(
                core.IngressSecurityRule(
                    source=peer, source_type=peer_type, protocol=protocol, is_stateless=stateless,
                    description=desc, **opts
                )
            )
        else:
            egress.append(
                core.EgressSecurityRule(
                    destination=peer, destination_type=peer_type, protocol=protocol, is_stateless=stateless,
                    description=desc, **opts
                )
            )
    return ingress, egress


def _sl_key(r, direction: str):
    ingress = direction == INGRESS
    opts = r.tcp_options or r.udp_options
    dmin, dmax = _port_range(opts)
    smin = smax = None
    if opts is not None and opts.source_port_range is not None:
        smin, smax = opts.source_port_range.min, opts.source_port_range.max
    itype = r.icmp_options.type if r.icmp_options else None
    icode = r.icmp_options.code if r.icmp_options else None
    return (
        direction,
        r.protocol,
        r.source_type if ingress else r.destination_type,
        r.source if ingress else r.destination,
        dmin, dmax, smin, smax, itype, icode,
        bool(r.is_stateless),
    )


def sl_keys_from_sdk(sl) -> list:
    keys = [_sl_key(r, INGRESS) for r in sl.ingress_security_rules or []]
    keys += [_sl_key(r, "EGRESS") for r in sl.egress_security_rules or []]
    return keys
