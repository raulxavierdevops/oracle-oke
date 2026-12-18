import re
"""Wizard flows with scripted answers ('' = accept the recommended default)."""
import yaml
from conftest import existing_vcn

from oke_foundation import auth, cli
from oke_foundation import config as C


def run_wizard(gw, answers, tmp_path, monkeypatch, capsys, eof_at_end=False):
    monkeypatch.chdir(tmp_path)
    it = iter(answers)

    def fake_input(prompt):
        try:
            return next(it)
        except StopIteration:
            if eof_at_end:
                raise EOFError from None
            raise AssertionError(f"pergunta inesperada: {prompt!r}") from None

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.delenv("OCI_REGION", raising=False)
    code = cli.main(["wizard", "--no-color", "--auth", "api_key", "--oci-config", "/inexistente"],
                    gateway_factory=lambda a, r: gw)
    out = capsys.readouterr().out
    assert next(it, None) is None, "respostas não usadas"
    path = tmp_path / "oke-foundation.yaml"
    data = yaml.safe_load(path.read_text()) if path.exists() else None
    return code, out, data


DEFAULTS_NEW_VCN = (
    ["sa-saopaulo-1", "", "1", "", "", "", "", "", "", ""]  # região, nome, compartment, cni, vcn, nome, cidr, api, lb, aceitar
    + ["", "", "", "", "", ""]  # segurança, cidrs api, cidrs lb, portas, egress, ssh
    + ["", "", "", "", ""]  # cluster?, versão, nome, tipo, services
    + ["", "", "", "", "", ""]  # pool, shape, ocpus, memória, nodes, max pods
    + [""]  # arquivo
)


def test_recommended_path(gw, tmp_path, monkeypatch, capsys):
    code, out, data = run_wizard(gw, DEFAULTS_NEW_VCN + ["n"], tmp_path, monkeypatch, capsys)
    assert code == 0
    assert "v1.34.1  (mais recente)" in out
    assert data["network"]["mode"] == "create"
    assert re.fullmatch(r"[a-z0-9]{8}", data["instance_id"])
    assert data["network"]["subnets"]["pods"]["cidr"] == "10.0.64.0/18"
    assert data["cluster"]["kubernetes_version"] == "v1.34.1"
    assert data["security"] == {"nsgs": True, "security_lists": "none"}
    assert data["access"]["api_allowed_cidrs"] == ["10.0.0.0/16"], "API privada acessível pela VCN"
    pool = data["node_pools"]["np1"]
    assert pool == {"name": "oke-dev-np1", "shape": "VM.Standard.E5.Flex", "ocpus": 1, "memory_gbs": 8,
                    "size": 1, "max_pods_per_node": 31}, "padrão mínimo; nome segue o cluster"
    assert "alta disponibilidade" in out
    assert C.validate_static(C.from_dict(data)).ok
    assert gw.managed() == [], "nada é criado sem confirmação"


def test_wizard_then_apply(gw, tmp_path, monkeypatch, capsys):
    code, out, _ = run_wizard(gw, DEFAULTS_NEW_VCN + ["", "sim"], tmp_path, monkeypatch, capsys)
    assert code == 0, out
    assert gw.by_key("cluster.main")["attrs"]["cni_type"] == "OCI_VCN_IP_NATIVE"


def test_custom_choices(gw, tmp_path, monkeypatch, capsys):
    answers = (
        ["sa-saopaulo-1", "meu-oke", "prd", "1", "2"]  # filtra compartment por texto, depois escolhe; Flannel
        + ["", "vcn-k8s", "172.16.0.0/16", "2", "2", "n"]  # VCN nova; API pública; LB privado; editar layout
        + ["sn-api", "", "", "sn-nodes", "10.0.16.0/20", "172.16.32.0/20", "", "sn-lb", "", ""]  # 1º CIDR fora da VCN  # api, workers, lb (nome, cidr, pública?)
        + ["3", "2"]  # somente Security Lists, stateless
        + ["203.0.113.10/32", "", "8080", "n", "n"]  # cidrs api, cidrs lb, portas, egress, ssh
        + ["", "2", "", "2", "", ""]  # cluster, versão 1.33.1, nome, enhanced, pods cidr, services
        + ["general", "3", "4", "24", "2"]  # pool, A1.Flex, ocpus, memória, nodes
        + [""]
        + ["n"]
    )
    code, out, data = run_wizard(gw, answers, tmp_path, monkeypatch, capsys)
    assert code == 0, out
    assert "Fora da VCN" in out
    net = data["network"]
    assert data["compartment_ocid"] == "ocid1.compartment.oc1..aaaaprd"
    assert data["cni"] == "FLANNEL_OVERLAY" and "pods" not in net["subnets"]
    assert net["vcn_name"] == "vcn-k8s" and net["vcn_cidrs"] == ["172.16.0.0/16"]
    assert net["subnets"]["api"] == {"name": "sn-api", "cidr": "172.16.0.0/28", "public": True}
    assert net["subnets"]["workers"]["name"] == "sn-nodes" and net["subnets"]["workers"]["cidr"] == "172.16.32.0/20"
    assert net["subnets"]["lb"]["public"] is False
    assert data["security"] == {"nsgs": False, "security_lists": "stateless"}
    assert data["access"]["api_allowed_cidrs"] == ["203.0.113.10/32"]
    assert data["access"]["lb_allowed_cidrs"] == ["172.16.0.0/16"], "LB privado sugere a própria VCN"
    assert data["access"]["lb_allowed_ports"] == [8080]
    assert data["access"]["workers_internet_egress"] is False
    assert data["cluster"]["kubernetes_version"] == "v1.33.1"
    assert data["cluster"]["type"] == "ENHANCED_CLUSTER" and data["cluster"]["public_api_endpoint"] is True
    assert data["node_pools"]["np1"] == {
        "name": "general", "shape": "VM.Standard.A1.Flex", "ocpus": 4, "memory_gbs": 24, "size": 2
    }
    assert C.validate_static(C.from_dict(data)).errors == []


def test_invalid_answers_are_asked_again(gw, tmp_path, monkeypatch, capsys):
    answers = (
        ["regiao errada", "sa-saopaulo-1", "Nome Invalido", "", "1", "", ""]
        + ["", "10.0.0.0/8", "10.0.0.0/16", "", "", ""]
        + ["", "", "", "", "", ""]
        + ["n"]  # sem cluster
        + [""]
        + ["n"]
    )
    code, out, data = run_wizard(gw, answers, tmp_path, monkeypatch, capsys)
    assert code == 0
    assert "Formato esperado" in out and "minúsculos" in out and "/16 a /30" in out
    assert data["cluster"] == {"enabled": False} and "node_pools" not in data


def test_existing_vcn_with_reused_subnet(gw, tmp_path, monkeypatch, capsys):
    vcn = existing_vcn(gw)  # tem a subnet legado-app 10.0.10.0/24
    answers = (
        ["sa-saopaulo-1", "", "1", ""]
        + ["2"]  # VCN existente (gateways completos: não pergunta)
        + ["", ""]  # api privada, lb público
        + ["s", "", "", "", "2"]  # reaproveitar: api, workers e pods novas; lb = legado-app
        + [""]  # aceitar
        + ["", "", "", "", "", ""]
        + ["n", ""]  # sem cluster; arquivo
        + ["n"]
    )
    code, out, data = run_wizard(gw, answers, tmp_path, monkeypatch, capsys)
    assert code == 0, out
    net = data["network"]
    assert net["mode"] == "extend" and net["vcn_ocid"] == vcn
    legado = [i for i, o in gw.objects.items() if o["name"] == "legado-app"][0]
    assert net["existing_subnets"] == {"lb": legado}
    assert set(net["subnets"]) == {"api", "workers", "pods"}
    for s in net["subnets"].values():
        assert not s["cidr"].startswith("10.0.10."), "não sobrepõe a subnet existente"


def test_cancel_with_ctrl_d(gw, tmp_path, monkeypatch, capsys):
    code, out, data = run_wizard(gw, ["sa-saopaulo-1", ""], tmp_path, monkeypatch, capsys, eof_at_end=True)
    assert code == 3 and "nada foi criado" in out and data is None


def test_versions_command(gw, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    code = cli.main(["versions", "--region", "sa-saopaulo-1", "--no-color"], gateway_factory=lambda a, r: gw)
    out = capsys.readouterr().out
    assert code == 0 and out.index("v1.34.1") < out.index("v1.33.1")


def test_auth_detection(monkeypatch):
    for var in ("OCI_CLI_AUTH", "OCI_CLI_CLOUD_SHELL"):
        monkeypatch.delenv(var, raising=False)
    assert auth.detect_method() == "api_key"
    monkeypatch.setenv("OCI_CLI_AUTH", "instance_principal")
    assert auth.detect_method() == "instance_principal"
    monkeypatch.setenv("OCI_CLI_AUTH", "instance_obo_user")
    assert auth.detect_method() == "cloud_shell"
    monkeypatch.delenv("OCI_CLI_AUTH")
    monkeypatch.setenv("OCI_CLI_CLOUD_SHELL", "True")
    assert auth.detect_method() == "cloud_shell"
    monkeypatch.setenv("OCI_REGION", "sa-vinhedo-1")
    assert auth.default_region("cloud_shell", "/inexistente", "DEFAULT") == "sa-vinhedo-1"


def test_cloud_shell_tenancy_from_environment(monkeypatch):
    monkeypatch.setenv("OCI_TENANCY", "ocid1.tenancy.oc1..usuario")
    assert auth.cloud_shell_tenancy("ocid1.tenancy.oc1..arquivo") == "ocid1.tenancy.oc1..usuario"
    monkeypatch.delenv("OCI_TENANCY")
    monkeypatch.delenv("OCI_CLI_TENANCY", raising=False)
    assert auth.cloud_shell_tenancy("ocid1.tenancy.oc1..arquivo") == "ocid1.tenancy.oc1..arquivo"
    assert auth.cloud_shell_tenancy(None) is None


def test_compartment_listing_error_falls_back_to_ocid(gw, tmp_path, monkeypatch, capsys):
    def fail():
        raise RuntimeError("404 NotAuthorizedOrNotFound")

    monkeypatch.setattr(gw, "list_compartments", fail)
    answers = DEFAULTS_NEW_VCN + ["n"]
    answers[2] = "ocid1.compartment.oc1..aaaadev"
    code, out, data = run_wizard(gw, answers, tmp_path, monkeypatch, capsys)
    assert "Não foi possível listar" in out
    assert data["compartment_ocid"] == "ocid1.compartment.oc1..aaaadev"


def test_nat_limit_zero_suggests_no_egress(gw, tmp_path, monkeypatch, capsys):
    gw.limit_values[("vcn", "nat-gateway-count")] = 0
    code, out, data = run_wizard(gw, DEFAULTS_NEW_VCN + ["n"], tmp_path, monkeypatch, capsys)
    assert code == 0 and "Free Tier" in out
    assert data["access"]["workers_internet_egress"] is False


def test_ssh_key_generated_in_auth_folder(gw, tmp_path, monkeypatch, capsys):
    import os
    import shutil
    import stat

    import pytest

    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen não instalado")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    answers = DEFAULTS_NEW_VCN[:15] + ["s", "", "", ""] + DEFAULTS_NEW_VCN[16:] + ["n"]
    code, out, data = run_wizard(gw, answers, tmp_path, monkeypatch, capsys)
    assert code == 0, out
    folder = home / ".oke-foundation" / "auth" / "oke-dev"
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(folder / "id_rsa").st_mode) == 0o600
    assert data["access"]["worker_ssh_allowed_cidrs"] == ["10.0.0.0/16"], "sugere o CIDR da VCN"
    pool = data["node_pools"]["np1"]
    assert pool["ssh_public_key_file"] == "~/.oke-foundation/auth/oke-dev/id_rsa.pub"
    assert "ssh_public_key" not in pool, "o YAML referencia o arquivo, sem copiar a chave"
    cfg = C.from_dict(data)
    assert cfg.node_pools["np1"].ssh_public_key.startswith("ssh-rsa ")
    assert "oke-foundation-oke-dev" in cfg.node_pools["np1"].ssh_public_key
    assert C.validate_static(cfg).errors == []



OKE_POLICY_ERROR = (400, "RelatedResourceNotAuthorizedOrNotFound", {},
                    "Unable to retrieve required tenancy details - please ensure OKE service policy is set up correctly.")


def test_missing_oke_service_policy_in_wizard(gw, tmp_path, monkeypatch, capsys):
    import oci

    def fail():
        raise oci.exceptions.ServiceError(*OKE_POLICY_ERROR)

    monkeypatch.setattr(gw, "node_shapes", fail)
    code, out, data = run_wizard(gw, DEFAULTS_NEW_VCN + ["n"], tmp_path, monkeypatch, capsys)
    assert code == 0, "o assistente continua e grava o YAML"
    assert "Allow service OKE to manage all-resources in tenancy" in out
    assert data["node_pools"]["np1"]["shape"] == "VM.Standard.E5.Flex"


def test_missing_oke_service_policy_in_plan(run, base, gw, monkeypatch):
    import oci

    def fail(_version):
        raise oci.exceptions.ServiceError(*OKE_POLICY_ERROR)

    monkeypatch.setattr(gw, "node_images", fail)
    code, _, err = run(base, gw, "plan")
    assert code == 1
    assert "Como resolver:" in err and "Allow service OKE to manage all-resources in tenancy" in err


def test_error_hints():
    from oke_foundation.gateway import oci_error_hint

    assert "Limites" in oci_error_hint("LimitExceeded", "NAT gateway limit per VCN reached")
    assert "policies IAM" in oci_error_hint("NotAuthorizedOrNotFound", "Authorization failed")
    assert oci_error_hint("InternalServerError", "boom") is None
