import copy
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))

from fake_gateway import NET_COMP, FakeGateway  # noqa: E402
from oke_foundation import cli  # noqa: E402

COMPARTMENT = "ocid1.compartment.oc1..aaaatest"

BASE = {
    "deployment": "test-oke",
    "instance_id": "t0000001",
    "region": "sa-saopaulo-1",
    "compartment_ocid": COMPARTMENT,
    "cni": "OCI_VCN_IP_NATIVE",
    "network": {
        "mode": "create",
        "vcn_cidrs": ["10.0.0.0/16"],
        "subnets": {
            "api": {"cidr": "10.0.0.0/28"},
            "lb": {"cidr": "10.0.1.0/24", "public": True},
            "workers": {"cidr": "10.0.16.0/20"},
            "pods": {"cidr": "10.0.64.0/18"},
        },
    },
    "cluster": {"enabled": True},
    "node_pools": {"general": {"shape": "VM.Standard.E5.Flex", "ocpus": 2, "memory_gbs": 16, "size": 3}},
}


@pytest.fixture
def base():
    return copy.deepcopy(BASE)


@pytest.fixture
def gw():
    return FakeGateway()


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """run(config_dict, gw, *args) -> (exit_code, stdout, stderr)."""
    monkeypatch.chdir(tmp_path)

    def _run(cfg, gateway, *args):
        path = tmp_path / "cfg.yaml"
        path.write_text(yaml.safe_dump(cfg))
        code = cli.main([args[0], "-c", str(path), "--no-color", *args[1:]], gateway_factory=lambda a, r: gateway)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


def existing_vcn(gw: FakeGateway, gateways=("internet_gateway", "nat_gateway", "service_gateway")) -> str:
    vcn = gw.add_existing("vcn", "legado-vcn", {"cidr_blocks": ["10.0.0.0/16"], "dns_label": "legado"})
    for kind in gateways:
        attrs = {"vcn_id": vcn}
        if kind == "service_gateway":
            attrs["service_ids"] = ["ocid1.service.oc1.sa-saopaulo-1.osn"]
        gw.add_existing(kind, f"legado-{kind}", attrs)
    gw.add_existing("subnet", "legado-app", {"vcn_id": vcn, "cidr_block": "10.0.10.0/24", "public": False, "dns_label": "app"})
    return vcn


__all__ = ["COMPARTMENT", "NET_COMP", "existing_vcn"]
