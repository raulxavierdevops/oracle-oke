"""Service limit pre-check: an exhausted limit stops the plan, not the apply halfway."""
import json

from oke_foundation.limits import shape_family


def test_shape_family():
    assert shape_family("VM.Standard.E5.Flex") == "standard-e5"
    assert shape_family("VM.Standard.A1.Flex") == "standard-a1"
    assert shape_family("VM.Standard3.Flex") == "standard3"
    assert shape_family("BM.Standard3.64") is None


def test_nat_limit_zero_blocks_plan_before_creating_anything(run, base, gw):
    gw.limit_values[("vcn", "nat-gateway-count")] = 0
    code, _, err = run(base, gw, "plan")
    assert code == 2 and "NAT Gateway" in err and "workers_internet_egress: false" in err
    code, _, err = run(base, gw, "apply", "--auto-approve")
    assert code == 2 and gw.managed() == [], "nada é criado quando o limite não comporta o plano"

    base["access"] = {"workers_internet_egress": False}
    code, out, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert "nat_gateway" not in {o["kind"] for o in gw.managed()}


def test_existing_resources_do_not_count_against_limits(run, base, gw):
    run(base, gw, "apply", "--auto-approve")
    gw.limit_values[("vcn", "nat-gateway-count")] = 0  # o NAT já existe: nada novo a criar
    code, _, err = run(base, gw, "plan")
    assert code == 0, err


def test_free_tier_a1_limits(run, base, gw):
    gw.ads = gw.ads[:1]  # região com um único AD, como sa-vinhedo-1
    base["node_pools"]["general"] = {"shape": "VM.Standard.A1.Flex", "ocpus": 2, "memory_gbs": 16, "size": 3}
    code, _, err = run(base, gw, "plan")
    assert code == 2
    assert "OCPUs: o plano precisa de 6, disponível 4" in err
    assert "memória (GB): o plano precisa de 48, disponível 24" in err

    base["node_pools"]["general"] = {"shape": "VM.Standard.A1.Flex", "ocpus": 2, "memory_gbs": 12, "size": 2}
    code, _, err = run(base, gw, "plan")
    assert code == 0, err


def test_unreadable_limits_only_warn(run, base, gw):
    gw.limits_error = RuntimeError("403 NotAuthorizedOrNotFound")
    code, _, err = run(base, gw, "plan")
    assert code == 0 and "Não foi possível verificar os limites" in err


def test_unknown_limit_names_only_warn(run, base, gw):
    gw.limit_values = {k: v for k, v in gw.limit_values.items() if k[0] != "compute"}
    code, out, err = run(base, gw, "plan", "--json")
    assert code == 0
    assert "Limites não verificados" in err and "node_pool.general" in err
    json.loads(out)
