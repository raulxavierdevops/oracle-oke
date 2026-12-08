import pytest

from oke_foundation import config as C
from oke_foundation.model import ConfigError


def errors(data):
    return C.validate_static(C.from_dict(data)).errors


def test_base_is_valid(base):
    assert errors(base) == []


def test_unknown_key_is_rejected(base):
    base["network"]["vcn_cidr"] = "10.0.0.0/16"  # typo of vcn_cidrs
    with pytest.raises(ConfigError, match="vcn_cidr"):
        C.from_dict(base)


def test_missing_required_key():
    with pytest.raises(ConfigError, match="cni"):
        C.from_dict({"deployment": "x1", "region": "r", "compartment_ocid": "ocid1.compartment.oc1..a"})


def test_default_subnets_for_slash16(base):
    del base["network"]["subnets"]
    cfg = C.from_dict(base)
    assert set(cfg.network.subnets) == {"api", "lb", "workers", "pods"}
    assert C.validate_static(cfg).errors == []


def test_tenancy_root_is_rejected(base):
    base["compartment_ocid"] = "ocid1.tenancy.oc1..aaaa"
    assert any("raiz" in e for e in errors(base))


def test_api_open_to_internet_requires_explicit_flag(base):
    base["access"] = {"api_allowed_cidrs": ["0.0.0.0/0"]}
    assert any("0.0.0.0/0" in e for e in errors(base))
    base["access"]["allow_public_api_from_anywhere"] = True
    assert errors(base) == []


def test_ssh_from_anywhere_is_rejected(base):
    base["access"] = {"worker_ssh_allowed_cidrs": ["0.0.0.0/0"]}
    assert any("SSH" in e for e in errors(base))


def test_native_requires_pods_subnet(base):
    del base["network"]["subnets"]["pods"]
    assert any("subnets.pods" in e for e in errors(base))


def test_flannel_does_not_require_pods_subnet(base):
    base["cni"] = "FLANNEL_OVERLAY"
    del base["network"]["subnets"]["pods"]
    assert errors(base) == []


def test_subnet_outside_vcn(base):
    base["network"]["subnets"]["lb"]["cidr"] = "172.16.0.0/24"
    assert any("não está contida" in e for e in errors(base))


def test_overlapping_subnets(base):
    base["network"]["subnets"]["lb"]["cidr"] = "10.0.16.0/24"
    assert any("sobrepostos" in e for e in errors(base))


def test_flannel_pods_cidr_overlapping_vcn(base):
    base["cni"] = "FLANNEL_OVERLAY"
    base["cluster"]["pods_cidr"] = "10.0.128.0/17"
    assert any("pods_cidr" in e for e in errors(base))


def test_services_cidr_overlapping_vcn(base):
    base["cluster"]["services_cidr"] = "10.0.0.0/16"
    assert any("services_cidr" in e for e in errors(base))


def test_pod_subnet_capacity(base):
    base["network"]["subnets"]["pods"]["cidr"] = "10.0.64.0/26"  # 61 usable IPs
    assert any("IPs de pods" in e for e in errors(base))  # 3 nodes x 31 pods = 93


def test_pod_subnet_low_headroom_is_warning(base):
    base["network"]["subnets"]["pods"]["cidr"] = "10.0.64.0/25"  # 125 usable, needs 93 (x1.2 = 112)
    f = C.validate_static(C.from_dict(base))
    assert f.errors == []
    f2_pool = base["node_pools"]["general"]
    f2_pool["size"] = 4  # 124 needed: still fits, but less than 20% headroom
    f = C.validate_static(C.from_dict(base))
    assert f.errors == [] and any("folga" in w for w in f.warnings)


def test_flex_shape_requires_ocpus(base):
    del base["node_pools"]["general"]["ocpus"]
    assert any("Flex" in e for e in errors(base))


def test_public_endpoint_requires_public_subnet(base):
    base["cluster"]["public_api_endpoint"] = True
    assert any("public_api_endpoint" in e for e in errors(base))


def test_extend_requires_vcn_ocid(base):
    base["network"]["mode"] = "extend"
    assert any("vcn_ocid" in e for e in errors(base))


def test_existing_requires_all_roles(base):
    base["network"] = {"mode": "existing", "existing_subnets": {"api": "ocid1.subnet.oc1.r.a"}}
    errs = errors(base)
    assert any("existing_subnets.workers" in e for e in errs)
    assert any("existing_subnets.pods" in e for e in errs)
