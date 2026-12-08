import json

from conftest import existing_vcn

from oke_foundation import config as C
from oke_foundation import rules as R
from oke_foundation import seclists as SL
from oke_foundation.config import AccessConfig
from oke_foundation.netcalc import overlaps, suggest_layout

CIDRS = {"api": "10.0.0.0/28", "lb": "10.0.1.0/24", "workers": "10.0.16.0/20", "pods": "10.0.64.0/18"}
OSN_CIDR = "all-gru-services-in-oracle-services-network"


def kinds(gw):
    out = {}
    for o in gw.managed():
        out[o["kind"]] = out.get(o["kind"], 0) + 1
    return out


def ops(run, cfg, gw):
    _, out, _ = run(cfg, gw, "plan", "--json")
    return {a["address"]: a for a in json.loads(out)["actions"]}


# ---- seclists (pure) --------------------------------------------------------
def test_stateful_lists_use_subnet_cidrs():
    lists = SL.build(True, AccessConfig(), CIDRS, OSN_CIDR, stateless=False, roles=list(CIDRS))
    assert set(lists) == set(CIDRS)
    workers = [k for k, _ in lists["workers"]]
    assert ("INGRESS", R.ALL, "CIDR_BLOCK", CIDRS["pods"], None, None, None, None, None, None, False) in workers
    assert any(k[2] == "SERVICE_CIDR_BLOCK" and k[3] == OSN_CIDR for k in workers)
    assert not any(k[-1] for k in workers), "stateful"


def test_stateless_lists_add_return_rules():
    lists = SL.build(False, AccessConfig(), CIDRS, OSN_CIDR, stateless=True, roles=["api"])
    keys = [k for k, _ in lists["api"]]
    forward = ("INGRESS", R.TCP, "CIDR_BLOCK", CIDRS["workers"], 6443, 6443, None, None, None, None, True)
    back = ("EGRESS", R.TCP, "CIDR_BLOCK", CIDRS["workers"], None, None, 6443, 6443, None, None, True)
    assert forward in keys and back in keys
    assert all(k[-1] for k in keys)
    assert len(keys) == len(set(keys))


def test_lists_only_for_requested_roles():
    lists = SL.build(True, AccessConfig(), CIDRS, OSN_CIDR, stateless=False, roles=["workers"])
    assert list(lists) == ["workers"]


def test_no_rules_at_all_is_rejected(base):
    base["security"] = {"nsgs": False, "security_lists": "none"}
    errors = C.validate_static(C.from_dict(base)).errors
    assert any("não teriam regras" in e for e in errors)


# ---- lifecycle ---------------------------------------------------------------
def test_apply_with_stateful_security_lists(run, base, gw):
    base["security"] = {"nsgs": True, "security_lists": "stateful"}
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw)["security_list"] == 4 and kinds(gw)["nsg"] == 4
    sl = gw.by_key("security_list.workers")
    assert gw.by_key("subnet.workers")["attrs"]["security_list_ids"] == [sl["id"]]
    assert sl["attrs"]["rules"] and not any(k[-1] for k, _ in sl["attrs"]["rules"])
    assert set(a["op"] for a in ops(run, base, gw).values()) == {"noop"}


def test_security_lists_only(run, base, gw):
    base["security"] = {"nsgs": False, "security_lists": "stateless"}
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert "nsg" not in kinds(gw)
    assert gw.by_key("cluster.main")["attrs"]["endpoint_nsg_ids"] == []
    assert gw.by_key("node_pool.general")["attrs"]["nsg_ids"] == []


def test_switch_from_nsg_only_to_security_lists(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["security"] = {"nsgs": True, "security_lists": "stateful"}
    plan = ops(run, base, gw)
    assert plan["security_list.workers"]["op"] == "create"
    assert plan["subnet.workers"]["op"] == "update"
    assert plan["subnet.workers"]["changes"] == ["associação: security lists"]
    assert plan["security_list.empty"]["op"] == "delete"
    code, _, err = run(base, gw, "apply", "--auto-approve", "--allow-delete")
    assert code == 0, err
    assert set(a["op"] for a in ops(run, base, gw).values()) == {"noop"}


def test_security_list_drift_is_repaired(run, base, gw):
    base["security"] = {"nsgs": True, "security_lists": "stateful"}
    run(base, gw, "apply", "--auto-approve")
    sl_id = gw.by_key("security_list.api")["id"]
    gw.objects[sl_id]["attrs"]["rules"] = gw.objects[sl_id]["attrs"]["rules"][:-1]  # edited in the console
    assert ops(run, base, gw)["security_list.api"]["op"] == "update"
    run(base, gw, "apply", "--auto-approve")
    assert ops(run, base, gw)["security_list.api"]["op"] == "noop"


def test_visibility_change_is_blocked(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    base["network"]["subnets"]["lb"]["public"] = False
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "visibilidade" in err


def test_custom_names(run, base, gw):
    base["network"]["vcn_name"] = "vcn-corporativa"
    base["network"]["subnets"]["workers"]["name"] = "sn-k8s-nodes"
    run(base, gw, "apply", "--auto-approve")
    assert gw.by_key("vcn.main")["name"] == "vcn-corporativa"
    assert gw.by_key("subnet.workers")["name"] == "sn-k8s-nodes"
    assert gw.by_key("subnet.api")["name"] == "test-oke-sn-api"


def test_extend_reusing_one_subnet(run, base, gw):
    vcn = existing_vcn(gw)
    lb = gw.add_existing("subnet", "lb-corporativo", {"vcn_id": vcn, "cidr_block": "10.0.200.0/24", "public": True})
    base["network"] = {
        "mode": "extend",
        "vcn_ocid": vcn,
        "existing_subnets": {"lb": lb},
        "subnets": {k: v for k, v in base["network"]["subnets"].items() if k != "lb"},
    }
    base["security"] = {"security_lists": "stateful"}
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert kinds(gw)["subnet"] == 3
    assert gw.by_key("cluster.main")["attrs"]["lb_subnet_ids"] == [lb]
    assert "security_list.lb" not in {o["tags"]["okef-key"] for o in gw.managed()}
    workers_sl = [k for k, _ in gw.by_key("security_list.workers")["attrs"]["rules"]]
    assert any(k[3] == "10.0.200.0/24" for k in workers_sl), "regras apontam para o CIDR da subnet reaproveitada"
    # only private subnets were created: no internet gateway needed
    assert "internet_gateway" not in kinds(gw)


def test_extend_reused_subnet_from_other_vcn(run, base, gw):
    vcn = existing_vcn(gw)
    other = gw.add_existing("vcn", "outra", {"cidr_blocks": ["10.9.0.0/16"], "dns_label": None})
    lb = gw.add_existing("subnet", "lb", {"vcn_id": other, "cidr_block": "10.9.1.0/24", "public": True})
    base["network"] = {"mode": "extend", "vcn_ocid": vcn, "existing_subnets": {"lb": lb},
                       "subnets": {k: v for k, v in base["network"]["subnets"].items() if k != "lb"}}
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "não pertence à VCN" in err


# ---- CIDR suggestions -------------------------------------------------------
def test_suggest_layout_readable_for_slash16():
    assert suggest_layout(["10.0.0.0/16"], [], ["api", "lb", "workers", "pods"]) == CIDRS


def test_suggest_layout_avoids_taken_and_shrinks():
    taken = ["10.0.0.0/17", "10.0.128.0/18"]
    layout = suggest_layout(["10.0.0.0/16"], taken, ["api", "lb", "workers", "pods"])
    assert set(layout) == {"api", "lb", "workers", "pods"}
    cidrs = list(layout.values())
    for i, a in enumerate(cidrs):
        assert not any(overlaps(a, t) for t in taken)
        assert not any(overlaps(a, b) for b in cidrs[i + 1 :])


def test_suggest_layout_small_vcn():
    layout = suggest_layout(["192.168.0.0/24"], [], ["api", "lb", "workers"])
    assert set(layout) == {"api", "lb", "workers"}
    assert suggest_layout(["10.0.0.0/28"], [], ["api", "lb", "workers"]) == {}
