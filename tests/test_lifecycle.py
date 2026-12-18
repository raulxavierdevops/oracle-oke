import copy
"""End-to-end flows through the CLI against the in-memory fake OCI."""
import json

from conftest import existing_vcn


def kinds(gw):
    out = {}
    for o in gw.managed():
        out[o["kind"]] = out.get(o["kind"], 0) + 1
    return out


def plan_json(run, cfg, gw):
    code, out, _ = run(cfg, gw, "plan", "--json")
    return code, json.loads(out)


def ops(plan):
    return {a["address"]: a["op"] for a in plan["actions"]}


# ---------------------------------------------------------------------------
def test_full_native_create_then_idempotent(run, base, gw):
    code, out, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw) == {
        "vcn": 1, "internet_gateway": 1, "nat_gateway": 1, "service_gateway": 1,
        "route_table": 2, "security_list": 1, "nsg": 4, "subnet": 4, "cluster": 1, "node_pool": 1,
    }
    cluster = gw.by_key("cluster.main")["attrs"]
    assert cluster["cni_type"] == "OCI_VCN_IP_NATIVE"
    assert cluster["kubernetes_version"] == "v1.34.1"  # 'latest'
    assert cluster["pods_cidr"] is None
    assert cluster["endpoint_nsg_ids"] == [gw.by_key("nsg.api")["id"]]

    pool = gw.by_key("node_pool.general")["attrs"]
    assert len(pool["placement"]) == 3
    assert pool["pod_subnet_ids"] == [gw.by_key("subnet.pods")["id"]]
    assert pool["image_id"] == "ocid1.image.oc1..x86"
    assert pool["max_pods_per_node"] == 31

    subnet = gw.by_key("subnet.workers")["attrs"]
    assert subnet["route_table_id"] == gw.by_key("route_table.private")["id"]
    assert subnet["security_list_ids"] == [gw.by_key("security_list.empty")["id"]]
    assert gw.by_key("subnet.lb")["attrs"]["route_table_id"] == gw.by_key("route_table.public")["id"]

    # Every managed object carries both tags.
    for o in gw.managed():
        assert o["tags"]["okef-deployment"] == "test-oke" and o["tags"]["okef-key"]

    # Second run: nothing to do.
    calls = len(gw.calls)
    code, plan = plan_json(run, base, gw)
    assert code == 0
    assert set(ops(plan).values()) == {"noop"}
    code, out, _ = run(base, gw, "apply", "--auto-approve")
    assert code == 0 and "Nada a fazer" in out
    assert len(gw.calls) == calls


def test_flannel_has_no_pod_resources(run, base, gw):
    base["cni"] = "FLANNEL_OVERLAY"
    del base["network"]["subnets"]["pods"]
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw)["nsg"] == 3 and kinds(gw)["subnet"] == 3
    cluster = gw.by_key("cluster.main")["attrs"]
    assert cluster["cni_type"] == "FLANNEL_OVERLAY" and cluster["pods_cidr"] == "10.244.0.0/16"
    assert "pod_subnet_ids" not in gw.by_key("node_pool.general")["attrs"]


def test_network_only(run, base, gw):
    base["cluster"] = {"enabled": False}
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert "cluster" not in kinds(gw) and "node_pool" not in kinds(gw)
    assert kinds(gw)["subnet"] == 4


def test_detailed_exitcode(run, base, gw):
    code, _, _ = run(base, gw, "plan", "--detailed-exitcode")
    assert code == 4
    run(base, gw, "apply", "--auto-approve")
    code, _, _ = run(base, gw, "plan", "--detailed-exitcode")
    assert code == 0


def test_apply_requires_confirmation(run, base, gw, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "nao")
    code, out, _ = run(base, gw, "apply")
    assert code == 3 and gw.managed() == []


# ---------------------------------------------------------------------------
def test_resume_after_partial_failure(run, base, gw):
    gw.fail_on_create = "subnet"
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 1 and "falha simulada" in err and "reaproveitados" in err
    created_before = {o["id"] for o in gw.managed()}
    assert created_before and "subnet" not in kinds(gw)

    gw.fail_on_create = None
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert created_before <= {o["id"] for o in gw.managed()}, "recursos anteriores foram reaproveitados"
    assert kinds(gw)["vcn"] == 1 and kinds(gw)["nsg"] == 4


def test_nsg_drift_is_repaired(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    nsg = gw.by_key("nsg.workers")
    rules = gw.nsg_rules[nsg["id"]]
    rules.pop(next(iter(rules)))  # someone deleted a rule in the console
    gw.nsg_rules[nsg["id"]]["manual"] = (("INGRESS", "6", "CIDR_BLOCK", "0.0.0.0/0", 22, 22, None, None), "manual")

    _, plan = plan_json(run, base, gw)
    action = next(a for a in plan["actions"] if a["address"] == "nsg.workers")
    assert action["op"] == "update" and action["changes"] == ["regras: +1 -1"]

    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert "manual" not in gw.nsg_rules[nsg["id"]]
    _, plan = plan_json(run, base, gw)
    assert set(ops(plan).values()) == {"noop"}


def test_node_pool_resize(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["node_pools"]["general"]["size"] = 5
    _, plan = plan_json(run, base, gw)
    assert ops(plan)["node_pool.general"] == "update"
    run(base, gw, "apply", "--auto-approve")
    assert gw.by_key("node_pool.general")["attrs"]["size"] == 5


def test_node_pool_custom_name_and_rename(run, base, gw):
    base["node_pools"]["general"]["name"] = "meu-pool"
    run(base, gw, "apply", "--auto-approve")
    pool_id = gw.by_key("node_pool.general")["id"]
    assert gw.by_key("node_pool.general")["name"] == "meu-pool"
    base["node_pools"]["general"]["name"] = "pool-producao"
    _, plan = plan_json(run, base, gw)
    action = next(a for a in plan["actions"] if a["address"] == "node_pool.general")
    assert action["op"] == "update" and action["changes"] == ["nome: meu-pool -> pool-producao"]
    run(base, gw, "apply", "--auto-approve")
    assert gw.by_key("node_pool.general")["id"] == pool_id, "renomeia sem recriar"
    assert gw.by_key("node_pool.general")["name"] == "pool-producao"


def test_node_pool_default_name_and_size(run, base, gw):
    del base["node_pools"]["general"]["size"]
    run(base, gw, "apply", "--auto-approve")
    pool = gw.by_key("node_pool.general")
    assert pool["name"] == "test-oke-general" and pool["attrs"]["size"] == 1


def test_cni_change_is_blocked(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["cni"] = "FLANNEL_OVERLAY"
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "não pode ser alterado" in err


def test_disable_internet_egress_removes_nat(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["access"] = {"workers_internet_egress": False}
    _, plan = plan_json(run, base, gw)
    o = ops(plan)
    assert o["route_table.private"] == "update"
    assert o["nat_gateway.nat"] == "delete"
    assert o["nsg.workers"] == "update"
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 2 and "--allow-delete" in err, "remoção sem --allow-delete é recusada"
    assert "nat_gateway" in kinds(gw)
    code, _, err = run(base, gw, "apply", "--auto-approve", "--allow-delete")
    assert code == 0, err
    assert "nat_gateway" not in kinds(gw)


def test_apply_with_deletions_requires_typing_deployment_name(run, base, gw, monkeypatch):
    run(base, gw, "apply", "--auto-approve")
    base["access"] = {"workers_internet_egress": False}
    monkeypatch.setattr("builtins.input", lambda _: "sim")
    code, out, _ = run(base, gw, "apply")
    assert code == 3 and "REMOVE 1 recurso" in out and "nat_gateway.nat" in out
    assert "nat_gateway" in kinds(gw)
    monkeypatch.setattr("builtins.input", lambda _: "test-oke")
    code, _, err = run(base, gw, "apply")
    assert code == 0, err
    assert "nat_gateway" not in kinds(gw)


def test_same_deployment_name_other_instance_is_blocked(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    before = len(gw.managed())
    other = copy.deepcopy(base)
    other["instance_id"] = "z9999999"
    code, _, err = run(other, gw, "plan")
    assert code == 2 and "t0000001" in err
    code, out, err = run(other, gw, "destroy", "--auto-approve")
    assert code == 0 and "NÃO serão removidos" in err
    assert len(gw.managed()) == before, "destroy de outra configuração não toca nos recursos"


def test_missing_instance_id_suggests_one(run, base, gw):
    del base["instance_id"]
    code, _, err = run(base, gw, "validate", "--offline")
    assert code == 2 and "instance_id:" in err


def test_destroy_removes_everything_in_order(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    code, out, err = run(base, gw, "destroy", "--auto-approve")
    assert code == 0, err
    assert gw.managed() == []


def test_destroy_requires_typing_deployment_name(run, base, gw, monkeypatch):
    run(base, gw, "apply", "--auto-approve")
    monkeypatch.setattr("builtins.input", lambda _: "sim")
    code, _, _ = run(base, gw, "destroy")
    assert code == 3 and gw.managed()


# ---------------------------------------------------------------------------
def extend_cfg(base, vcn):
    base["network"] = {
        "mode": "extend",
        "vcn_ocid": vcn,
        "subnets": {
            "api": {"cidr": "10.0.0.0/28"},
            "lb": {"cidr": "10.0.1.0/24", "public": True},
            "workers": {"cidr": "10.0.16.0/20"},
            "pods": {"cidr": "10.0.64.0/18"},
        },
    }
    return base


def test_extend_reuses_existing_gateways_and_destroy_keeps_them(run, base, gw):
    vcn = existing_vcn(gw)
    cfg = extend_cfg(base, vcn)
    code, _, err = run(cfg, gw, "apply", "--auto-approve")
    assert code == 0, err
    k = kinds(gw)
    assert "vcn" not in k and "nat_gateway" not in k and "internet_gateway" not in k
    assert k["subnet"] == 4 and k["nsg"] == 4
    assert gw.by_key("subnet.api")["attrs"]["vcn_id"] == vcn

    pre_existing = {i for i, o in gw.objects.items() if not o["tags"]}
    code, _, err = run(cfg, gw, "destroy", "--auto-approve")
    assert code == 0, err
    assert gw.managed() == []
    assert pre_existing == set(gw.objects), "recursos pré-existentes não podem ser removidos"


def test_extend_missing_gateway(run, base, gw):
    vcn = existing_vcn(gw, gateways=("internet_gateway", "service_gateway"))
    cfg = extend_cfg(base, vcn)
    code, _, err = run(cfg, gw, "plan")
    assert code == 2 and "nat gateway" in err

    cfg["network"]["create_missing_gateways"] = True
    code, _, err = run(cfg, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw)["nat_gateway"] == 1


def test_extend_overlap_with_existing_subnet(run, base, gw):
    vcn = existing_vcn(gw)
    cfg = extend_cfg(base, vcn)
    cfg["network"]["subnets"]["lb"]["cidr"] = "10.0.10.0/25"  # legado-app is 10.0.10.0/24
    code, _, err = run(cfg, gw, "plan")
    assert code == 2 and "legado-app" in err


def test_existing_subnets_mode(run, base, gw):
    vcn = existing_vcn(gw)
    subnets = {}
    for role, cidr, public in (("api", "10.0.0.0/28", False), ("workers", "10.0.16.0/20", False),
                               ("lb", "10.0.1.0/24", True), ("pods", "10.0.64.0/18", False)):
        subnets[role] = gw.add_existing("subnet", f"pronta-{role}", {"vcn_id": vcn, "cidr_block": cidr, "public": public})
    base["network"] = {"mode": "existing", "existing_subnets": subnets}
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw) == {"nsg": 4, "cluster": 1, "node_pool": 1}
    cluster = gw.by_key("cluster.main")["attrs"]
    assert cluster["vcn_id"] == vcn and cluster["endpoint_subnet_id"] == subnets["api"]


def test_existing_subnets_from_different_vcns(run, base, gw):
    vcn_a = existing_vcn(gw)
    vcn_b = gw.add_existing("vcn", "outra", {"cidr_blocks": ["10.1.0.0/16"], "dns_label": None})
    mk = lambda v, c: gw.add_existing("subnet", "s", {"vcn_id": v, "cidr_block": c, "public": False})  # noqa: E731
    base["network"] = {"mode": "existing", "existing_subnets": {
        "api": mk(vcn_a, "10.0.0.0/28"), "workers": mk(vcn_b, "10.1.16.0/20"),
        "lb": mk(vcn_a, "10.0.1.0/24"), "pods": mk(vcn_a, "10.0.64.0/18")}}
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "VCNs diferentes" in err


def test_unavailable_kubernetes_version(run, base, gw):
    base["cluster"]["kubernetes_version"] = "v1.20.0"
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "não está disponível" in err


def test_state_file_and_output(run, base, gw, tmp_path):
    run(base, gw, "apply", "--auto-approve")
    state = json.loads((tmp_path / ".oke-foundation" / "test-oke.json").read_text())
    assert state["resources"]["cluster.main"] == gw.by_key("cluster.main")["id"]
    code, out, _ = run(base, gw, "output")
    assert code == 0 and "create-kubeconfig" in out and "PRIVATE_ENDPOINT" in out


def test_extend_dns_label_conflict(run, base, gw):
    vcn = existing_vcn(gw)
    gw.add_existing("subnet", "legado-api", {"vcn_id": vcn, "cidr_block": "10.0.200.0/24", "public": False, "dns_label": "okeapi"})
    cfg = extend_cfg(base, vcn)
    code, _, err = run(cfg, gw, "plan")
    assert code == 2 and "okeapi" in err
    cfg["network"]["subnets"]["api"]["dns_label"] = "k8sapi"
    code, _, err = run(cfg, gw, "plan")
    assert code == 0, err


def test_node_pool_shape_change_cycles_nodes(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    pool_id = gw.by_key("node_pool.general")["id"]
    base["node_pools"]["general"].update({"shape": "VM.Standard.A1.Flex", "ocpus": 4, "memory_gbs": 24})
    _, plan = plan_json(run, base, gw)
    action = next(a for a in plan["actions"] if a["address"] == "node_pool.general")
    assert action["op"] == "update"
    assert action["changes"][0] == "shape: VM.Standard.E5.Flex -> VM.Standard.A1.Flex"
    assert any(c.startswith("recursos:") for c in action["changes"])
    assert any("substituídos gradualmente" in c for c in action["changes"])
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    pool = gw.by_key("node_pool.general")
    assert pool["id"] == pool_id and gw.cycled == 1
    assert pool["attrs"]["shape"] == "VM.Standard.A1.Flex" and pool["attrs"]["ocpus"] == 4
    assert pool["attrs"]["image_id"] == "ocid1.image.oc1..arm", "shape ARM troca para imagem ARM"
    _, plan = plan_json(run, base, gw)
    assert ops(plan)["node_pool.general"] == "noop"


def test_node_pool_labels_keep_running_image(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    gw.by_key("node_pool.general")["attrs"]["image_id"] = "ocid1.image.oc1..old"  # imagem mais antiga em uso
    base["node_pools"]["general"]["labels"] = {"tier": "app"}
    _, plan = plan_json(run, base, gw)
    action = next(a for a in plan["actions"] if a["address"] == "node_pool.general")
    assert action["changes"][0] == "labels" and "imagem" not in action["changes"]
    run(base, gw, "apply", "--auto-approve")
    pool = gw.by_key("node_pool.general")
    assert pool["attrs"]["labels"] == {"tier": "app"}
    assert pool["attrs"]["image_id"] == "ocid1.image.oc1..old", "imagem não escolhida pelo usuário é mantida"


def test_node_pool_resize_does_not_cycle(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["node_pools"]["general"]["size"] = 4
    run(base, gw, "apply", "--auto-approve")
    assert getattr(gw, "cycled", 0) == 0


def test_node_pool_max_pods_change_is_blocked(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["node_pools"]["general"]["max_pods_per_node"] = 60
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "max_pods_per_node" in err and "novo node pool" in err


def test_state_and_config_files_are_private(run, base, gw, tmp_path):
    import os
    import stat

    from oke_foundation import cli

    run(base, gw, "apply", "--auto-approve")
    state = tmp_path / ".oke-foundation" / "test-oke.json"
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / ".oke-foundation").st_mode) == 0o700

    out = tmp_path / "nova.yaml"
    out.write_text("antigo")
    os.chmod(out, 0o644)
    assert cli.main(["init", "-o", str(out), "--force"]) == 0
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600


def test_warns_when_config_would_be_committed(tmp_path, capsys):
    import shutil
    import subprocess

    import pytest

    from oke_foundation import cli

    if not shutil.which("git"):
        pytest.skip("git não instalado")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    cli.main(["init", "-o", str(tmp_path / "prod.yml")])
    assert "não é ignorado pelo .gitignore" in capsys.readouterr().err

    (tmp_path / ".gitignore").write_text("*.yml\n")
    cli.main(["init", "-o", str(tmp_path / "hml.yml")])
    assert "não é ignorado" not in capsys.readouterr().err


def test_imdsv1_disabled_by_default_and_reconciled(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    pool = gw.by_key("node_pool.general")
    assert pool["attrs"]["disable_legacy_imds"] is True

    # node pool antigo, criado com IMDSv1 ativo: o plano corrige com troca gradual dos nodes
    pool["attrs"]["disable_legacy_imds"] = False
    _, plan = plan_json(run, base, gw)
    action = next(a for a in plan["actions"] if a["address"] == "node_pool.general")
    assert action["changes"][0] == "IMDSv1: desativar (somente IMDSv2)"
    assert any("substituídos gradualmente" in c for c in action["changes"])
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert gw.by_key("node_pool.general")["attrs"]["disable_legacy_imds"] is True
    _, plan = plan_json(run, base, gw)
    assert ops(plan)["node_pool.general"] == "noop"
