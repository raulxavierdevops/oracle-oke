from oke_foundation import rules as R
from oke_foundation.config import AccessConfig
from oke_foundation.discovery import select_image
from oke_foundation.model import Ref

ANY = "0.0.0.0/0"


def peers(rule_list):
    return {r.peer for r in rule_list}


def test_flannel_has_no_pod_nsg_or_references():
    rules = R.build(native=False, access=AccessConfig())
    assert set(rules) == {"api", "workers", "lb"}
    for rule_list in rules.values():
        assert Ref("nsg", "pods") not in peers(rule_list)


def test_native_adds_pod_nsg_and_references():
    rules = R.build(native=True, access=AccessConfig())
    assert set(rules) == {"api", "workers", "pods", "lb"}
    assert Ref("nsg", "pods") in peers(rules["api"])
    assert Ref("nsg", "pods") in peers(rules["workers"])


def test_secure_defaults():
    rules = R.build(native=True, access=AccessConfig())
    ingress_api = [r for r in rules["api"] if r.direction == R.INGRESS]
    assert all(isinstance(r.peer, Ref) for r in ingress_api), "API não deve aceitar CIDRs externos por padrão"
    assert not any(r.port_min == 22 for r in rules["workers"]), "sem SSH por padrão"


def test_access_options_add_rules():
    acc = AccessConfig(api_allowed_cidrs=["203.0.113.0/24"], worker_ssh_allowed_cidrs=["10.1.0.0/24"])
    rules = R.build(native=False, access=acc)
    assert any(r.peer == "203.0.113.0/24" and r.port_min == R.K8S_API for r in rules["api"])
    assert any(r.peer == "10.1.0.0/24" and r.port_min == 22 for r in rules["workers"])


def test_internet_egress_toggle():
    on = R.build(native=True, access=AccessConfig(workers_internet_egress=True))
    off = R.build(native=True, access=AccessConfig(workers_internet_egress=False))
    egress_any = lambda rs: [r for r in rs if r.direction == R.EGRESS and r.peer == ANY]  # noqa: E731
    assert egress_any(on["workers"]) and egress_any(on["pods"])
    assert not egress_any(off["workers"]) and not egress_any(off["pods"])


def test_rule_keys_are_unique_per_nsg():
    for native in (True, False):
        for key, rule_list in R.build(native, AccessConfig()).items():
            keys = [r.key(str) for r in rule_list]
            assert len(keys) == len(set(keys)), key


IMAGES = [
    {"name": "Oracle-Linux-8.10-2025.09.01-0-OKE-1.34.1-880", "id": "old"},
    {"name": "Oracle-Linux-8.10-2025.10.01-0-OKE-1.34.1-900", "id": "x86"},
    {"name": "Oracle-Linux-8.10-aarch64-2025.10.01-0-OKE-1.34.1-900", "id": "arm"},
    {"name": "Oracle-Linux-8.10-Gen2-GPU-2025.10.01-0-OKE-1.34.1-900", "id": "gpu"},
    {"name": "Oracle-Linux-8.10-2025.10.01-0-OKE-1.34.10-900", "id": "other-version"},
]


def test_select_image_by_architecture_and_version():
    assert select_image(IMAGES, "v1.34.1", "VM.Standard.E5.Flex") == "x86"
    assert select_image(IMAGES, "v1.34.1", "VM.Standard.A1.Flex") == "arm"
    assert select_image(IMAGES, "v1.34.1", "VM.GPU.A10.1") == "gpu"
    assert select_image(IMAGES, "v1.33.1", "VM.Standard.E5.Flex") is None
