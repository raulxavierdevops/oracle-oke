"""SDK model construction of OciGateway, with the OCI clients replaced by mocks (no network)."""
from types import SimpleNamespace
from unittest import mock

import pytest
from oci.container_engine import models as ce
from oci.core import models as core

from oke_foundation import oci_gateway as G

CLUSTER_ATTRS = {
    "compartment_id": "ocid1.compartment.oc1..c",
    "vcn_id": "ocid1.vcn.oc1.r.v",
    "kubernetes_version": "v1.34.1",
    "type": "BASIC_CLUSTER",
    "endpoint_subnet_id": "ocid1.subnet.oc1.r.api",
    "endpoint_public": False,
    "endpoint_nsg_ids": ["ocid1.nsg.oc1.r.api"],
    "lb_subnet_ids": ["ocid1.subnet.oc1.r.lb"],
    "services_cidr": "10.96.0.0/16",
    "kms_key_id": None,
}

POOL_ATTRS = {
    "compartment_id": "ocid1.compartment.oc1..c",
    "cluster_id": "ocid1.cluster.oc1.r.c",
    "kubernetes_version": "v1.34.1",
    "shape": "VM.Standard.E5.Flex",
    "ocpus": 2,
    "memory_gbs": 16,
    "size": 3,
    "placement": [{"availability_domain": "AD-1", "subnet_id": "ocid1.subnet.oc1.r.w"}],
    "nsg_ids": ["ocid1.nsg.oc1.r.w"],
    "image_id": "ocid1.image.oc1..i",
    "boot_volume_gbs": None,
    "labels": {"pool": "general"},
    "ssh_public_key": None,
}


def work_request(entity_type):
    res = SimpleNamespace(entity_type=entity_type, action_type="CREATED", identifier=f"ocid1.{entity_type}.new")
    return SimpleNamespace(data=SimpleNamespace(id="wr1", status="SUCCEEDED", resources=[res]))


@pytest.fixture
def gw():
    g = object.__new__(G.OciGateway)
    g.region = "sa-saopaulo-1"
    g.vn, g.vn_ops, g.ce, g.ce_ops = mock.Mock(), mock.Mock(), mock.Mock(), mock.Mock()
    g.ce_ops.create_cluster_and_wait_for_state.return_value = work_request("cluster")
    g.ce_ops.create_node_pool_and_wait_for_state.return_value = work_request("nodepool")
    return g


@pytest.mark.parametrize(
    "cni,model,pods_cidr",
    [
        ("OCI_VCN_IP_NATIVE", ce.OciVcnIpNativeClusterPodNetworkOptionDetails, None),
        ("FLANNEL_OVERLAY", ce.FlannelOverlayClusterPodNetworkOptionDetails, "10.244.0.0/16"),
    ],
)
def test_create_cluster_details(gw, cni, model, pods_cidr):
    attrs = dict(CLUSTER_ATTRS, cni_type=cni, pods_cidr=pods_cidr)
    assert gw.create("cluster", "c1", attrs, {"t": "v"}) == "ocid1.cluster.new"
    details = gw.ce_ops.create_cluster_and_wait_for_state.call_args.args[0]
    assert isinstance(details, ce.CreateClusterDetails)
    assert isinstance(details.cluster_pod_network_options[0], model)
    assert details.cluster_pod_network_options[0].cni_type == cni
    assert details.endpoint_config.nsg_ids == ["ocid1.nsg.oc1.r.api"]
    assert details.options.service_lb_subnet_ids == ["ocid1.subnet.oc1.r.lb"]
    assert details.options.kubernetes_network_config.pods_cidr == pods_cidr
    assert details.freeform_tags == {"t": "v"}


def test_create_native_node_pool_details(gw):
    attrs = dict(
        POOL_ATTRS,
        cni_type="OCI_VCN_IP_NATIVE",
        pod_subnet_ids=["ocid1.subnet.oc1.r.p"],
        pod_nsg_ids=["ocid1.nsg.oc1.r.p"],
        max_pods_per_node=31,
    )
    assert gw.create("node_pool", "np", attrs, {}) == "ocid1.nodepool.new"
    d = gw.ce_ops.create_node_pool_and_wait_for_state.call_args.args[0]
    pod_net = d.node_config_details.node_pool_pod_network_option_details
    assert isinstance(pod_net, ce.OciVcnIpNativeNodePoolPodNetworkOptionDetails)
    assert pod_net.pod_subnet_ids == ["ocid1.subnet.oc1.r.p"] and pod_net.max_pods_per_node == 31
    assert d.node_shape_config.ocpus == 2 and d.node_shape_config.memory_in_gbs == 16
    assert d.node_config_details.placement_configs[0].availability_domain == "AD-1"
    assert d.initial_node_labels[0].key == "pool"


def test_create_flannel_node_pool_details(gw):
    gw.create("node_pool", "np", dict(POOL_ATTRS, cni_type="FLANNEL_OVERLAY"), {})
    d = gw.ce_ops.create_node_pool_and_wait_for_state.call_args.args[0]
    assert isinstance(
        d.node_config_details.node_pool_pod_network_option_details, ce.FlannelOverlayNodePoolPodNetworkOptionDetails
    )


def test_failed_work_request_raises(gw):
    gw.ce_ops.create_cluster_and_wait_for_state.return_value = SimpleNamespace(
        data=SimpleNamespace(id="wr9", status="FAILED", resources=[])
    )
    with pytest.raises(G.OkeFoundationError, match="FAILED"):
        gw.create("cluster", "c1", dict(CLUSTER_ATTRS, cni_type="FLANNEL_OVERLAY", pods_cidr="10.244.0.0/16"), {})


def test_subnet_details(gw):
    gw.vn_ops.create_subnet_and_wait_for_state.return_value = SimpleNamespace(data=SimpleNamespace(id="sn"))
    attrs = {
        "compartment_id": "c", "vcn_id": "v", "cidr_block": "10.0.0.0/28", "dns_label": "okeapi",
        "public": False, "route_table_id": "rt", "security_list_ids": ["sl"],
    }
    gw.create("subnet", "s", attrs, {})
    d = gw.vn_ops.create_subnet_and_wait_for_state.call_args.args[0]
    assert d.prohibit_public_ip_on_vnic is True and d.security_list_ids == ["sl"]


@pytest.mark.parametrize(
    "key",
    [
        ("INGRESS", "6", "NETWORK_SECURITY_GROUP", "ocid1.nsg.x", 6443, 6443, None, None),
        ("EGRESS", "6", "SERVICE_CIDR_BLOCK", "all-gru-services-in-oracle-services-network", 443, 443, None, None),
        ("INGRESS", "1", "CIDR_BLOCK", "0.0.0.0/0", None, None, 3, 4),
        ("EGRESS", "all", "CIDR_BLOCK", "0.0.0.0/0", None, None, None, None),
    ],
)
def test_rule_roundtrip(key):
    d = G.rule_to_sdk(key, "desc")
    assert isinstance(d, core.AddSecurityRuleDetails)
    as_returned = core.SecurityRule(
        direction=d.direction, protocol=d.protocol, source=d.source, source_type=d.source_type,
        destination=d.destination, destination_type=d.destination_type,
        tcp_options=d.tcp_options, udp_options=d.udp_options, icmp_options=d.icmp_options,
    )
    assert G.rule_key_from_sdk(as_returned) == key


def test_add_rules_batches_of_25(gw):
    key = ("EGRESS", "all", "CIDR_BLOCK", "0.0.0.0/0", None, None, None, None)
    gw.add_nsg_rules("nsg", [(key, "d")] * 30)
    assert gw.vn.add_network_security_group_security_rules.call_count == 2


def test_security_list_roundtrip():
    from oke_foundation import seclists as SL
    from oke_foundation.config import AccessConfig

    cidrs = {"api": "10.0.0.0/28", "lb": "10.0.1.0/24", "workers": "10.0.16.0/20", "pods": "10.0.64.0/18"}
    for stateless in (False, True):
        rules = SL.build(True, AccessConfig(), cidrs, "all-gru-services-in-oracle-services-network",
                         stateless=stateless, roles=list(cidrs))
        for role, role_rules in rules.items():
            ingress, egress = G.sl_rules_to_sdk(role_rules)
            assert all(isinstance(r, core.IngressSecurityRule) for r in ingress)
            assert all(r.is_stateless is stateless for r in ingress + egress)
            returned = core.SecurityList(ingress_security_rules=ingress, egress_security_rules=egress)
            assert sorted(G.sl_keys_from_sdk(returned), key=str) == sorted((k for k, _ in role_rules), key=str), role


def test_update_subnet_and_security_list(gw):
    gw.update("subnet", "sn", {"route_table_id": "rt", "security_list_ids": ["sl"]})
    details = gw.vn_ops.update_subnet_and_wait_for_state.call_args.args[1]
    assert details.route_table_id == "rt" and details.security_list_ids == ["sl"]
    key = ("EGRESS", "6", "CIDR_BLOCK", "10.0.0.0/28", 6443, 6443, None, None, None, None, False)
    gw.update("security_list", "sl", {"rules": [(key, "d")]})
    details = gw.vn_ops.update_security_list_and_wait_for_state.call_args.args[1]
    assert details.egress_security_rules[0].tcp_options.destination_port_range.min == 6443


def test_update_node_pool_name_and_size(gw):
    gw.ce_ops.update_node_pool_and_wait_for_state.return_value = work_request("nodepool")
    gw.update("node_pool", "np", {"size": 2, "name": "pool-producao"})
    details = gw.ce_ops.update_node_pool_and_wait_for_state.call_args.args[1]
    assert details.name == "pool-producao" and details.node_config_details.size == 2


def test_node_pool_update_details():
    from oke_foundation.oci_gateway import node_pool_update_details

    base = {"name": "p", "size": 3}
    d = node_pool_update_details(dict(base))
    assert d.node_pool_cycling_details is None and d.node_shape is None and d.node_config_details.size == 3

    d = node_pool_update_details(
        dict(
            base,
            cycle=True,
            shape="VM.Standard.E5.Flex",
            ocpus=2,
            memory_gbs=16,
            image_id="ocid1.image.oc1..x",
            boot_volume_gbs=None,
            labels={"a": "b"},
            ssh_public_key=None,
            placement=[{"availability_domain": "AD-1", "subnet_id": "ocid1.subnet.oc1..s"}],
        )
    )
    assert d.node_pool_cycling_details.is_node_cycling_enabled
    assert (d.node_pool_cycling_details.maximum_surge, d.node_pool_cycling_details.maximum_unavailable) == ("1", "0")
    assert d.node_shape_config.ocpus == 2 and d.node_source_details.image_id == "ocid1.image.oc1..x"
    assert d.node_config_details.placement_configs[0].subnet_id == "ocid1.subnet.oc1..s"
    assert d.initial_node_labels[0].key == "a"


def test_node_pool_attrs_from_sdk():
    from oci.container_engine import models as m
    from oke_foundation.oci_gateway import node_pool_attrs

    np = m.NodePoolSummary(
        kubernetes_version="v1.34.1",
        node_shape="VM.Standard.E5.Flex",
        node_shape_config=m.NodeShapeConfig(ocpus=2.0, memory_in_gbs=16.0),
        node_source_details=m.NodeSourceViaImageDetails(image_id="img", boot_volume_size_in_gbs=100),
        initial_node_labels=[m.KeyValue(key="k", value="v")],
        node_config_details=m.NodePoolNodeConfigDetails(
            size=3,
            placement_configs=[m.NodePoolPlacementConfigDetails(availability_domain="AD-2", subnet_id="s")],
            node_pool_pod_network_option_details=m.OciVcnIpNativeNodePoolPodNetworkOptionDetails(max_pods_per_node=31),
        ),
    )
    a = node_pool_attrs(np, "cl")
    assert a["size"] == 3 and a["ocpus"] == 2.0 and a["image_id"] == "img" and a["boot_volume_gbs"] == 100
    assert a["labels"] == {"k": "v"} and a["ads"] == ["AD-2"] and a["max_pods_per_node"] == 31


def test_limit_available_falls_back_to_limit_value(gw, monkeypatch):
    import oci

    gw.tenancy_id = "ocid1.tenancy.oc1..t"
    gw.limits = mock.Mock()
    gw.limits.get_resource_availability.return_value = SimpleNamespace(
        data=SimpleNamespace(fractional_availability=None, available=3)
    )
    assert gw.limit_available("compute", "standard-a1-core-count", "AD-1") == 3.0
    assert gw.limits.get_resource_availability.call_args.kwargs["availability_domain"] == "AD-1"

    gw.limits.get_resource_availability.side_effect = oci.exceptions.ServiceError(400, "NotSupported", {}, "x")
    monkeypatch.setattr(G, "_list_all", lambda fn, *a, **k: [SimpleNamespace(value=0)])
    assert gw.limit_available("vcn", "nat-gateway-count", None) == 0.0


def test_limit_definitions_skip_deprecated(gw, monkeypatch):
    gw.tenancy_id = "ocid1.tenancy.oc1..t"
    gw.limits = mock.Mock()
    defs = [
        SimpleNamespace(name="vcn-count", scope_type="REGION", is_resource_availability_supported=True, is_deprecated=False),
        SimpleNamespace(name="old-count", scope_type="REGION", is_resource_availability_supported=True, is_deprecated=True),
    ]
    monkeypatch.setattr(G, "_list_all", lambda fn, *a, **k: defs)
    assert gw.limit_definitions("vcn") == {"vcn-count": {"scope": "REGION", "availability": True}}


def test_node_pool_disables_imdsv1_by_default(gw):
    gw.create("node_pool", "np", dict(POOL_ATTRS, cni_type="FLANNEL_OVERLAY"), {})
    d = gw.ce_ops.create_node_pool_and_wait_for_state.call_args.args[0]
    assert d.node_metadata == {"areLegacyImdsEndpointsDisabled": "true"}

    gw.create("node_pool", "np", dict(POOL_ATTRS, cni_type="FLANNEL_OVERLAY", disable_legacy_imds=False), {})
    d = gw.ce_ops.create_node_pool_and_wait_for_state.call_args.args[0]
    assert d.node_metadata is None


def test_imds_metadata_keeps_other_keys():
    assert G.imds_metadata({"user_data": "x"}, True) == {"user_data": "x", "areLegacyImdsEndpointsDisabled": "true"}
    assert G.imds_metadata({"user_data": "x", "areLegacyImdsEndpointsDisabled": "true"}, False) == {"user_data": "x"}


def test_node_pool_update_sends_imds_metadata():
    d = G.node_pool_update_details(
        dict(
            name="p", size=1, cycle=True, shape="VM.Standard.E5.Flex", ocpus=1, memory_gbs=8,
            image_id="i", boot_volume_gbs=None, labels={}, ssh_public_key=None,
            placement=[{"availability_domain": "AD-1", "subnet_id": "s"}],
            node_metadata={"user_data": "x"}, disable_legacy_imds=True,
        )
    )
    assert d.node_metadata == {"user_data": "x", "areLegacyImdsEndpointsDisabled": "true"}


def test_find_managed_reads_full_node_pool_for_metadata(gw):
    tags = {"okef-deployment": "d", "okef-instance": "i", "okef-key": "node_pool.np1"}
    cluster = SimpleNamespace(id="cl", freeform_tags=tags | {"okef-key": "cluster.main"}, compartment_id="c",
                              name="d", cluster_pod_network_options=[], kubernetes_version="v1", vcn_id="v",
                              lifecycle_state="ACTIVE")
    summary = SimpleNamespace(id="np", freeform_tags=tags, lifecycle_state="ACTIVE")
    full = ce.NodePool(
        id="np", name="d-np1", compartment_id="c", freeform_tags=tags, kubernetes_version="v1",
        node_shape="VM.Standard.E5.Flex", node_metadata={"areLegacyImdsEndpointsDisabled": "true"},
    )
    gw.ce.get_node_pool.return_value = SimpleNamespace(data=full)
    with mock.patch.object(G, "_list_all", side_effect=lambda fn, *a, **k: [cluster] if fn is gw.ce.list_clusters else
                           ([summary] if fn is gw.ce.list_node_pools else [])):
        snaps = gw.find_managed("d", "c", "c", [])
    pool = next(s for s in snaps if s.kind == "node_pool")
    assert pool.attrs["node_metadata"] == {"areLegacyImdsEndpointsDisabled": "true"}
