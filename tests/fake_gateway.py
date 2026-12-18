"""In-memory CloudGateway that mimics the OCI constraints relevant to ordering."""
from __future__ import annotations

import itertools
from typing import Any, Dict, List, Optional

from oke_foundation.gateway import CloudGateway
from oke_foundation.model import TAG_DEPLOYMENT, OkeFoundationError, Snapshot

OSN = {"id": "ocid1.service.oc1.sa-saopaulo-1.osn", "cidr_block": "all-gru-services-in-oracle-services-network"}
NET_COMP = "ocid1.compartment.oc1..net"

PARENT_KEYS = ("vcn_id", "cluster_id")


class FakeGateway(CloudGateway):
    def __init__(self, region: str = "sa-saopaulo-1"):
        self.region = region
        self.objects: Dict[str, Dict[str, Any]] = {}
        self.nsg_rules: Dict[str, Dict[str, tuple]] = {}
        self.calls: List[tuple] = []
        self.versions = ["v1.32.1", "v1.33.1", "v1.34.1"]
        self.ads = ["Uocm:SA-SAOPAULO-1-AD-1", "Uocm:SA-SAOPAULO-1-AD-2", "Uocm:SA-SAOPAULO-1-AD-3"]
        self.images = [
            {"name": "Oracle-Linux-8.10-2025.09.01-0-OKE-1.34.1-880", "id": "ocid1.image.oc1..old"},
            {"name": "Oracle-Linux-8.10-2025.10.01-0-OKE-1.34.1-900", "id": "ocid1.image.oc1..x86"},
            {"name": "Oracle-Linux-8.10-aarch64-2025.10.01-0-OKE-1.34.1-900", "id": "ocid1.image.oc1..arm"},
            {"name": "Oracle-Linux-8.10-Gen2-GPU-2025.10.01-0-OKE-1.34.1-900", "id": "ocid1.image.oc1..gpu"},
            {"name": "Oracle-Linux-8.10-2025.10.01-0-OKE-1.33.1-900", "id": "ocid1.image.oc1..v133"},
        ]
        # (service, limit) -> available (per AD for compute, as in the OCI)
        self.limit_values = {
            ("vcn", "vcn-count"): 50,
            ("vcn", "nat-gateway-count"): 5,
            ("vcn", "internet-gateway-count"): 5,
            ("vcn", "service-gateway-count"): 5,
            ("container-engine", "cluster-count"): 15,
            ("compute", "standard-e5-core-count"): 100,
            ("compute", "standard-e5-memory-count"): 1000,
            ("compute", "standard-a1-core-count"): 4,
            ("compute", "standard-a1-memory-count"): 24,
        }
        self.limits_error: Optional[Exception] = None
        self.fail_on_create: Optional[str] = None
        self._ids = itertools.count(1)

    # ---- helpers for tests ---------------------------------------------
    def _new_id(self, kind: str) -> str:
        return f"ocid1.{kind.replace('_', '')}.oc1.sa-saopaulo-1.fake{next(self._ids)}"

    def add_existing(self, kind: str, name: str, attrs: Dict[str, Any], compartment: str = NET_COMP) -> str:
        oid = self._new_id(kind)
        self.objects[oid] = {"kind": kind, "name": name, "attrs": dict(attrs), "tags": {}, "compartment": compartment}
        return oid

    def managed(self, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        return [
            dict(o, id=i)
            for i, o in self.objects.items()
            if o["tags"].get(TAG_DEPLOYMENT) and not o.get("default") and (kind is None or o["kind"] == kind)
        ]

    def by_key(self, address: str) -> Dict[str, Any]:
        [obj] = [o for o in self.managed() if o["tags"].get("okef-key") == address]
        return obj

    def _snap(self, oid: str) -> Snapshot:
        o = self.objects[oid]
        attrs = dict(o["attrs"])
        if o["kind"] == "nsg":
            attrs["rules"] = [(key, rid) for rid, (key, _) in self.nsg_rules.get(oid, {}).items()]
        if o["kind"] == "security_list":
            attrs["rules"] = [key for key, _ in o["attrs"].get("rules", [])]
        if o["kind"] == "route_table":
            attrs["rules"] = [
                (r["destination"], r["destination_type"], r["network_entity_id"]) for r in o["attrs"].get("rules", [])
            ]
        if o["kind"] == "node_pool":
            attrs["ads"] = sorted(p["availability_domain"] for p in o["attrs"]["placement"])
            attrs["node_metadata"] = (
                {"areLegacyImdsEndpointsDisabled": "true"} if o["attrs"].get("disable_legacy_imds", True) else {}
            )
        return Snapshot(o["kind"], oid, o["name"], attrs, dict(o["tags"]), o["compartment"])

    # ---- discovery ------------------------------------------------------
    def get_osn_service(self):
        return dict(OSN)

    def get_vcn(self, vcn_id):
        if vcn_id not in self.objects:
            raise OkeFoundationError(f"VCN {vcn_id} não encontrada")
        return self._snap(vcn_id)

    def get_subnet(self, subnet_id):
        return self._snap(subnet_id)

    def list_vcn_gateways(self, compartment_id, vcn_id):
        found = {}
        for oid, o in self.objects.items():
            if o["kind"].endswith("_gateway") and o["attrs"].get("vcn_id") == vcn_id and o["kind"] not in found:
                found[o["kind"]] = self._snap(oid)
        return found

    def list_vcn_subnets(self, compartment_ids, vcn_id):
        return [self._snap(i) for i, o in self.objects.items() if o["kind"] == "subnet" and o["attrs"]["vcn_id"] == vcn_id]

    def find_managed(self, deployment, network_compartment, cluster_compartment, vcn_ids):
        return [self._snap(i) for i, o in self.objects.items() if o["tags"].get(TAG_DEPLOYMENT) == deployment]

    def list_compartments(self):
        return [
            {"name": "dev", "id": "ocid1.compartment.oc1..aaaadev", "path": "app/dev"},
            {"name": "prd", "id": "ocid1.compartment.oc1..aaaaprd", "path": "app/prd"},
        ]

    def list_vcns(self, compartment_id):
        return [self._snap(i) for i, o in self.objects.items() if o["kind"] == "vcn" and not o["tags"]]

    def node_shapes(self):
        return ["VM.Standard.E4.Flex", "VM.Standard.E5.Flex", "VM.Standard.A1.Flex", "VM.Standard3.Flex", "BM.Standard3.64"]

    def kubernetes_versions(self):
        return list(self.versions)

    def node_images(self, kubernetes_version):
        return list(self.images)

    def availability_domains(self):
        return list(self.ads)

    def limit_definitions(self, service):
        if self.limits_error:
            raise self.limits_error
        return {
            name: {"scope": "AD" if svc == "compute" else "REGION"}
            for svc, name in self.limit_values
            if svc == service
        }

    def limit_available(self, service, name, availability_domain):
        return self.limit_values.get((service, name))

    # ---- mutation -------------------------------------------------------
    def create(self, kind, name, attrs, tags):
        self.calls.append(("create", kind, name))
        if self.fail_on_create == kind:
            raise OkeFoundationError(f"falha simulada ao criar {kind}")
        for key in PARENT_KEYS:
            if key in attrs and attrs[key] not in self.objects:
                raise OkeFoundationError(f"{kind}: {key} {attrs[key]} não existe")
        stored = dict(attrs)
        if kind == "vcn":
            stored["cidr_blocks"] = list(attrs["cidr_blocks"])
        if kind == "service_gateway":
            stored["service_ids"] = [attrs["service_id"]]
        oid = self._new_id(kind)
        self.objects[oid] = {"kind": kind, "name": name, "attrs": stored, "tags": dict(tags), "compartment": attrs["compartment_id"]}
        if kind == "nsg":
            self.nsg_rules[oid] = {}
        if kind == "vcn":
            # Like the OCI: a VCN comes with a default route table and security list
            # that inherit the VCN's freeform tags (okef-key included).
            for default_kind in ("route_table", "security_list"):
                self.objects[self._new_id(default_kind)] = {
                    "kind": default_kind,
                    "name": f"Default {default_kind} for {name}",
                    "attrs": {"vcn_id": oid, "rules": []},
                    "tags": dict(tags),
                    "compartment": attrs["compartment_id"],
                    "default": True,
                }
        return oid

    def update(self, kind, resource_id, attrs):
        self.calls.append(("update", kind, resource_id))
        obj = self.objects[resource_id]
        if kind in ("route_table", "security_list"):
            obj["attrs"]["rules"] = attrs["rules"]
        elif kind == "subnet":
            obj["attrs"]["route_table_id"] = attrs["route_table_id"]
            obj["attrs"]["security_list_ids"] = attrs["security_list_ids"]
        elif kind == "node_pool":
            obj["attrs"]["size"] = attrs["size"]
            obj["name"] = attrs.get("name") or obj["name"]
            self.cycled = getattr(self, "cycled", 0) + bool(attrs.get("cycle"))
            if attrs.get("cycle"):
                for k in ("shape", "ocpus", "memory_gbs", "image_id", "boot_volume_gbs", "labels", "ssh_public_key",
                          "placement", "disable_legacy_imds"):
                    obj["attrs"][k] = attrs[k]
        else:
            raise OkeFoundationError(f"update não suportado: {kind}")

    def delete(self, kind, resource_id):
        self.calls.append(("delete", kind, resource_id))
        if resource_id not in self.objects:
            raise OkeFoundationError(f"{resource_id} não existe")
        if kind == "vcn":  # the OCI removes the VCN's default resources with it
            for i in [i for i, o in self.objects.items() if o.get("default") and o["attrs"]["vcn_id"] == resource_id]:
                del self.objects[i]
        children = [
            i for i, o in self.objects.items() if any(o["attrs"].get(k) == resource_id for k in PARENT_KEYS)
        ]
        if children:
            raise OkeFoundationError(f"{kind} {resource_id} ainda possui dependentes: {children}")
        refs = [
            i
            for i, o in self.objects.items()
            if resource_id in _flatten(o["attrs"]) and i != resource_id
        ]
        if refs:
            raise OkeFoundationError(f"{kind} {resource_id} está em uso por {refs}")
        if kind == "nsg":
            for other, rules in self.nsg_rules.items():
                if other != resource_id and any(k[3] == resource_id for k, _ in rules.values()):
                    raise OkeFoundationError(f"NSG {resource_id} é referenciado por regras do NSG {other}")
            self.nsg_rules.pop(resource_id, None)
        del self.objects[resource_id]

    def add_nsg_rules(self, nsg_id, rules):
        self.calls.append(("add_rules", nsg_id, len(rules)))
        for key, desc in rules:
            if key[2] == "NETWORK_SECURITY_GROUP" and key[3] not in self.objects:
                raise OkeFoundationError(f"regra referencia NSG inexistente {key[3]}")
            self.nsg_rules[nsg_id][f"rule{next(self._ids)}"] = (key, desc)

    def remove_nsg_rules(self, nsg_id, rule_ids):
        self.calls.append(("remove_rules", nsg_id, len(rule_ids)))
        for rid in rule_ids:
            del self.nsg_rules[nsg_id][rid]


def _flatten(value) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [x for v in value.values() for x in _flatten(v)]
    if isinstance(value, list):
        return [x for v in value for x in _flatten(v)]
    return []
