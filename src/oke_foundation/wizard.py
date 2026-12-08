"""Interactive, step-by-step wizard that writes the YAML configuration.

Every step offers a recommended default (Enter accepts it), lets the user pick an
existing resource by name (or paste its OCID) or type their own value.
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import yaml

from . import config as C
from . import limits, netcalc
from .discovery import _version_tuple
from .gateway import CloudGateway
from .model import Snapshot

TOTAL_STEPS = 9
ROLE_LABEL = {
    "api": "Endpoint da API Kubernetes",
    "workers": "Worker nodes",
    "pods": "Pods (VCN-Native)",
    "lb": "Load balancers",
}
RECOMMENDED_SHAPES = [
    ("VM.Standard.E5.Flex", "AMD, uso geral"),
    ("VM.Standard.E4.Flex", "AMD, uso geral"),
    ("VM.Standard.A1.Flex", "ARM Ampere, menor custo"),
    ("VM.Standard3.Flex", "Intel, uso geral"),
]
_REGION = re.compile(r"^[a-z]{2,}(-[a-z0-9]+)+-\d+$")


class WizardAborted(Exception):
    pass


class Prompter:
    """Terminal questions. input_fn/out are injectable for tests."""

    def __init__(self, input_fn: Optional[Callable[[str], str]] = None, out: Callable[[str], None] = print):
        self._input = input_fn or (lambda prompt: input(prompt))
        self.out = out

    def _read(self, prompt: str) -> str:
        try:
            return self._input(prompt).strip()
        except EOFError:
            raise WizardAborted() from None

    def section(self, number: int, title: str) -> None:
        self.out("")
        self.out(f"── Passo {number}/{TOTAL_STEPS}: {title} " + "─" * max(0, 50 - len(title)))

    def info(self, text: str) -> None:
        self.out(f"  {text}")

    def ask(self, question: str, default: Optional[str] = None, validate=None, required: bool = True) -> str:
        while True:
            hint = f" [{default}]" if default else ""
            answer = self._read(f"  {question}{hint}: ") or (default or "")
            if not answer:
                if not required:
                    return ""
                self.out("    Resposta obrigatória.")
                continue
            error = validate(answer) if validate else None
            if error:
                self.out(f"    {error}")
                continue
            return answer

    def confirm(self, question: str, default: bool = True) -> bool:
        hint = "S/n" if default else "s/N"
        while True:
            answer = self._read(f"  {question} [{hint}]: ").lower()
            if not answer:
                return default
            if answer in ("s", "sim", "y", "yes"):
                return True
            if answer in ("n", "nao", "não", "no"):
                return False
            self.out("    Responda 's' ou 'n'.")

    def choose(
        self,
        question: str,
        options: Sequence[Tuple[str, Any]],
        default: Optional[int] = 0,
        ocid_kind: Optional[str] = None,
    ) -> Any:
        """Numbered menu. Text filters the list; an OCID (of ocid_kind) is returned as-is."""
        options = list(options)
        shown = options
        while True:
            full = shown is options
            self.out(f"  {question}")
            for i, (label, _) in enumerate(shown, 1):
                mark = "  ← recomendado" if full and default is not None and i - 1 == default else ""
                self.out(f"    {i:>2}) {label}{mark}")
            hints = []
            if len(options) > 8 or not full:
                hints.append("digite um texto para filtrar" if full else "Enter volta à lista completa")
            if ocid_kind:
                hints.append("ou cole um OCID")
            use_default = full and default is not None
            prompt = "  Escolha"
            if hints:
                prompt += f" ({'; '.join(hints)})"
            if use_default:
                prompt += f" [{default + 1}]"
            answer = self._read(prompt + ": ")
            if not answer:
                if use_default:
                    return options[default][1]
                shown = options
                continue
            if ocid_kind and answer.startswith(f"ocid1.{ocid_kind}."):
                return answer
            if answer.isdigit():
                if 1 <= int(answer) <= len(shown):
                    return shown[int(answer) - 1][1]
                self.out("    Opção inválida.")
                continue
            filtered = [o for o in options if answer.lower() in o[0].lower()]
            if filtered:
                shown = filtered
            else:
                self.out("    Nada encontrado com esse filtro.")


# ---------------------------------------------------------------------------
def _cidr_list(text: str) -> List[str]:
    """Comma-separated CIDRs; a bare IP becomes /32 (the OCI requires CIDR notation)."""
    out = []
    for c in (c.strip() for c in text.split(",")):
        if c:
            out.append(str(ipaddress.ip_network(c, strict=False)) if netcalc.is_valid(c) else c)
    return out


def _validate_cidrs(text: str) -> Optional[str]:
    bad = [c for c in _cidr_list(text) if not netcalc.is_valid(c)]
    return f"CIDR inválido: {', '.join(bad)}" if bad else None


def _short(ocid: str) -> str:
    return f"…{ocid[-8:]}" if len(ocid) > 12 else ocid


def _usable(cidr: str) -> str:
    return f"{netcalc.usable_ips(cidr):,} IPs".replace(",", ".")


class Wizard:
    def __init__(self, p: Prompter, gateway_for_region: Callable[[str], CloudGateway], region_default: Optional[str],
                 auth_description: str):
        self.p = p
        self.gateway_for_region = gateway_for_region
        self.region_default = region_default
        self.auth_description = auth_description
        self.gw: Optional[CloudGateway] = None
        self.cfg: Dict[str, Any] = {}

    # ------------------------------------------------------------------
    def run(self) -> Dict[str, Any]:
        self.step_environment()
        self.step_name()
        self.step_compartment()
        self.step_cni()
        self.step_network()
        self.step_security()
        self.step_access()
        self.step_cluster()
        self.step_node_pool()
        self.cfg["freeform_tags"] = {"created-by": "oke-foundation"}
        return self.cfg

    # ---- 1 ------------------------------------------------------------
    def step_environment(self) -> None:
        p = self.p
        p.section(1, "Ambiente")
        p.info(f"Autenticação: {self.auth_description}")
        p.info("A ferramenta usa a sessão já autenticada; nenhuma credencial é gravada no arquivo.")
        region = p.ask(
            "Região OCI",
            self.region_default,
            validate=lambda r: None if _REGION.match(r) else "Formato esperado: sa-saopaulo-1, us-ashburn-1...",
        )
        self.cfg["region"] = region
        self.gw = self.gateway_for_region(region)

    # ---- 2 ------------------------------------------------------------
    def step_name(self) -> None:
        p = self.p
        p.section(2, "Nome da implantação")
        p.info("Prefixo dos recursos (ex.: <nome>-vcn, <nome>-sn-workers) e identificador para plan/apply/destroy.")
        self.cfg["deployment"] = p.ask(
            "Nome",
            "oke-dev",
            validate=lambda n: None if C._DEPLOYMENT.match(n) else "Use 2-30 caracteres minúsculos, dígitos ou '-'",
        )
        self.cfg["instance_id"] = C.new_instance_id()
        p.info(f"Identificador único gerado: {self.cfg['instance_id']} (mantenha-o no arquivo; evita conflito com")
        p.info("outra implantação de mesmo nome no compartment)")

    # ---- 3 ------------------------------------------------------------
    def step_compartment(self) -> None:
        p = self.p
        p.section(3, "Compartment")
        try:
            comps = self.gw.list_compartments()
        except Exception as exc:  # noqa: BLE001 - listing is a convenience: fall back to typing the OCID
            p.info(f"Não foi possível listar os compartments ({_first_line(exc)}).")
            comps = []
        if comps:
            choice = p.choose(
                "Compartment de destino:",
                [(f"{c['path']}  ({_short(c['id'])})", c["id"]) for c in comps],
                default=None,
                ocid_kind="compartment",
            )
        else:
            p.info("Nenhum compartment listado (permissão de leitura ausente?).")
            choice = p.ask("OCID do compartment", validate=lambda v: None if v.startswith("ocid1.compartment.") else "OCID inválido")
        self.cfg["compartment_ocid"] = choice

    # ---- 4 ------------------------------------------------------------
    def step_cni(self) -> None:
        p = self.p
        p.section(4, "CNI (rede dos pods)")
        p.info("A escolha é definitiva: o OKE não permite trocar o CNI de um cluster existente.")
        self.cfg["cni"] = p.choose(
            "Tipo de rede dos pods:",
            [
                ("OCI VCN-Native: pods com IP da VCN, NSG por pod, virtual nodes", C.CNI_NATIVE),
                ("Flannel overlay: pods em rede overlay, economiza IPs da VCN", C.CNI_FLANNEL),
            ],
        )

    # ---- 5 ------------------------------------------------------------
    def step_network(self) -> None:
        p = self.p
        p.section(5, "Rede")
        native = self.cfg["cni"] == C.CNI_NATIVE
        roles = [r for r in C.SUBNET_ROLES if r != "pods" or native]
        vcns = self.gw.list_vcns(self.cfg["compartment_ocid"])
        options = [("Criar uma VCN nova", "new")]
        options += [(f"Usar a VCN existente {v.name} ({', '.join(v.attrs['cidr_blocks'])})", v) for v in vcns]
        choice = p.choose("VCN:", options, ocid_kind="vcn")

        net: Dict[str, Any] = {}
        existing_subnets: List[Snapshot] = []
        if choice == "new":
            dep = self.cfg["deployment"]
            net["mode"] = "create"
            net["vcn_name"] = p.ask("Nome da VCN", f"{dep}-vcn")
            cidr = p.ask("Bloco CIDR da VCN (sugestão simples: /16)", "10.0.0.0/16", validate=_validate_vcn_cidr)
            net["vcn_cidrs"] = [cidr]
            vcn_cidrs = [cidr]
        else:
            vcn = choice if isinstance(choice, Snapshot) else self.gw.get_vcn(choice)
            net["mode"] = "extend"
            net["vcn_ocid"] = vcn.id
            vcn_cidrs = vcn.attrs["cidr_blocks"]
            gateways = self.gw.list_vcn_gateways(vcn.compartment_id, vcn.id)
            self._nat_exists = "nat_gateway" in gateways
            for kind, label in (("internet_gateway", "Internet Gateway"), ("nat_gateway", "NAT Gateway"),
                                ("service_gateway", "Service Gateway")):
                found = gateways.get(kind)
                p.info(f"{label}: {'reaproveitado (' + found.name + ')' if found else 'não encontrado'}")
            if len(gateways) < 3:
                net["create_missing_gateways"] = p.confirm("Criar os gateways ausentes que forem necessários?", True)
            comps = sorted({vcn.compartment_id, self.cfg["compartment_ocid"]})
            existing_subnets = self.gw.list_vcn_subnets(comps, vcn.id)

        visibility = self._ask_visibility()
        taken = [s.attrs["cidr_block"] for s in existing_subnets]

        reused: Dict[str, str] = {}
        if existing_subnets and p.confirm("Reaproveitar alguma subnet existente da VCN?", False):
            for role in roles:
                opts = [("Criar nova (sugestão)", None)]
                opts += [
                    (f"{s.name} {s.attrs['cidr_block']} ({'pública' if s.attrs.get('public') else 'privada'})", s.id)
                    for s in existing_subnets
                    if s.id not in reused.values()
                ]
                picked = p.choose(f"{ROLE_LABEL[role]}:", opts, ocid_kind="subnet")
                if picked:
                    reused[role] = picked

        to_create = [r for r in roles if r not in reused]
        suggestion = netcalc.suggest_layout(vcn_cidrs, taken, to_create)
        subnets: Dict[str, Dict[str, Any]] = {}
        if to_create:
            dep = self.cfg["deployment"]
            for role in to_create:
                subnets[role] = {"name": f"{dep}-sn-{role}", "cidr": suggestion.get(role, ""), "public": visibility[role]}
            self._show_layout(subnets, reused, existing_subnets)
            if any(not s["cidr"] for s in subnets.values()) or not p.confirm("Aceitar nomes e blocos sugeridos?", True):
                self._edit_subnets(subnets, vcn_cidrs, taken)
        net["subnets"] = {r: {k: v for k, v in s.items()} for r, s in subnets.items()}
        if reused:
            net["existing_subnets"] = reused
            if not subnets:
                net = {"mode": "existing", "existing_subnets": reused}
        self.cfg["network"] = net
        if "api" in reused:
            api = next((s for s in existing_subnets if s.id == reused["api"]), None)
            self._api_public = bool(api and api.attrs.get("public"))
        else:
            self._api_public = visibility["api"]
        self._lb_public = visibility["lb"]
        self._vcn_cidrs = vcn_cidrs
        self._created_roles = list(subnets)

    def _ask_visibility(self) -> Dict[str, bool]:
        p = self.p
        api_public = p.choose(
            "Endpoint da API Kubernetes:",
            [
                ("Privado: acessível só de dentro da VCN, VPN ou bastion", False),
                ("Público: IP público, restrito aos CIDRs que você informar", True),
            ],
        )
        lb_public = p.choose(
            "Load balancers dos Services:",
            [
                ("Públicos: aplicações expostas à internet", True),
                ("Privados: acessíveis só pela rede interna", False),
            ],
        )
        return {"api": api_public, "lb": lb_public, "workers": False, "pods": False}

    def _show_layout(self, subnets: Dict[str, Dict[str, Any]], reused: Dict[str, str], existing: List[Snapshot]) -> None:
        p = self.p
        p.info("")
        p.info(f"{'Papel':<28} {'Nome':<26} {'CIDR':<18} {'Tipo':<8} Capacidade")
        for role, s in subnets.items():
            cap = _usable(s["cidr"]) if s["cidr"] else "-"
            p.info(f"{ROLE_LABEL[role]:<28} {s['name']:<26} {s['cidr'] or '(sem espaço)':<18} "
                   f"{'pública' if s['public'] else 'privada':<8} {cap}")
        by_id = {s.id: s for s in existing}
        for role, sid in reused.items():
            snap = by_id.get(sid)
            name = snap.name if snap else _short(sid)
            cidr = snap.attrs["cidr_block"] if snap else "?"
            p.info(f"{ROLE_LABEL[role]:<28} {name:<26} {cidr:<18} {'existente':<8}")
        p.info("")

    def _edit_subnets(self, subnets: Dict[str, Dict[str, Any]], vcn_cidrs: List[str], taken: List[str]) -> None:
        p = self.p
        for role, s in subnets.items():
            p.info(f"{ROLE_LABEL[role]}:")
            s["name"] = p.ask("  Nome", s["name"])
            others = taken + [o["cidr"] for r, o in subnets.items() if r != role and o["cidr"]]

            def check(cidr: str, others=others) -> Optional[str]:
                if not netcalc.is_valid(cidr):
                    return "CIDR inválido"
                if not netcalc.contained_in_any(cidr, vcn_cidrs):
                    return f"Fora da VCN ({', '.join(vcn_cidrs)})"
                if any(netcalc.overlaps(cidr, o) for o in others):
                    return "Sobrepõe outra subnet"
                return None

            s["cidr"] = p.ask("  CIDR", s["cidr"] or None, validate=check)
            s["public"] = p.confirm("  Pública?", s["public"])

    # ---- 6 ------------------------------------------------------------
    def step_security(self) -> None:
        p = self.p
        p.section(6, "Regras de segurança")
        if not self._created_roles:
            p.info("Nenhuma subnet será criada: as Security Lists existentes não serão alteradas.")
            nsgs = p.confirm("Criar NSGs com as regras do OKE (recomendado)?", True)
            self.cfg["security"] = {"nsgs": nsgs, "security_lists": "none"}
            return
        mode = p.choose(
            "Onde ficam as regras de tráfego:",
            [
                ("NSGs por papel (Security Lists das novas subnets ficam vazias)", "nsg"),
                ("NSGs + Security Lists (regras duplicadas nos dois níveis)", "both"),
                ("Somente Security Lists", "sl"),
            ],
        )
        sl = "none"
        if mode in ("both", "sl"):
            sl = p.choose(
                "Tipo das Security Lists:",
                [
                    ("Stateful: o retorno do tráfego é liberado automaticamente", "stateful"),
                    ("Stateless: sem rastreamento de conexão; regras de retorno são geradas", "stateless"),
                ],
            )
        self.cfg["security"] = {"nsgs": mode != "sl", "security_lists": sl}

    # ---- 7 ------------------------------------------------------------
    def step_access(self) -> None:
        p = self.p
        p.section(7, "Acesso")
        access: Dict[str, Any] = {}
        if self._api_public:
            p.info("A API é pública: informe quem pode acessá-la (ex.: IP do escritório 203.0.113.10/32).")
            cidrs = _cidr_list(p.ask("CIDRs com acesso à API (separados por vírgula)", validate=_validate_cidrs))
            if C.ANYWHERE in cidrs:
                if p.confirm("0.0.0.0/0 abre a API para a internet inteira. Confirmar?", False):
                    access["allow_public_api_from_anywhere"] = True
                else:
                    cidrs = [c for c in cidrs if c != C.ANYWHERE]
            access["api_allowed_cidrs"] = cidrs
        else:
            p.info("Além dos nodes, quem mais acessa a API privada? A VCN inteira permite Cloud Shell em rede")
            p.info("privada e bastions; acrescente CIDRs de VPN/on-premises separados por vírgula ('-' = ninguém).")
            extra = p.ask("CIDRs com acesso à API", ", ".join(self._vcn_cidrs),
                          validate=lambda t: None if t == "-" else _validate_cidrs(t))
            access["api_allowed_cidrs"] = [] if extra == "-" else _cidr_list(extra)

        lb_default = C.ANYWHERE if self._lb_public else ", ".join(self._vcn_cidrs)
        access["lb_allowed_cidrs"] = _cidr_list(
            p.ask("CIDRs que podem acessar os load balancers", lb_default, validate=_validate_cidrs)
        )
        ports = p.ask("Portas dos load balancers", "80, 443",
                      validate=lambda t: None if all(x.strip().isdigit() for x in t.split(",")) else "Use números, ex.: 80, 443")
        access["lb_allowed_ports"] = [int(x) for x in ports.split(",")]
        egress_default = True
        if not getattr(self, "_nat_exists", False) and limits.nat_available(self.gw) is False:
            p.info("Sua conta não tem limite para NAT Gateway (comum em contas Free Tier). Sem NAT, os nodes")
            p.info("falam com o OKE e com o OCIR pelo Service Gateway, mas não baixam imagens da internet.")
            p.info("Para ter NAT: migre para Pay As You Go ou peça aumento em Governança → Limites.")
            egress_default = False
        access["workers_internet_egress"] = p.confirm(
            "Permitir saída dos nodes para a internet via NAT (registries públicos como Docker Hub)?", egress_default
        )
        self._ssh_key = None
        p.info("SSH nos nodes é opcional: o cluster é administrado com kubectl. Os nodes ficam numa subnet")
        p.info("privada, então o acesso SSH vem de dentro da VCN (rede privada do Cloud Shell ou bastion).")
        if p.confirm("Liberar SSH nos worker nodes?", False):
            cidrs = p.ask("CIDRs com acesso SSH (de dentro da VCN)", self._vcn_cidr_hint(), validate=_validate_ssh_cidrs)
            access["worker_ssh_allowed_cidrs"] = _cidr_list(cidrs)
            self._ssh_key = self._ask_ssh_key()
        self.cfg["access"] = access

    def _vcn_cidr_hint(self) -> Optional[str]:
        net = self.cfg.get("network", {})
        cidrs = net.get("vcn_cidrs") or getattr(self, "_vcn_cidrs", None)
        return ", ".join(cidrs) if cidrs else None

    def _ask_ssh_key(self) -> str:
        p = self.p
        default = DEFAULT_SSH_KEY + ".pub"
        if not os.path.isfile(os.path.expanduser(default)):
            p.info(f"Nenhuma chave encontrada em {default}.")
            if p.confirm(f"Gerar uma chave SSH nova neste ambiente ({DEFAULT_SSH_KEY})?", True):
                error = generate_ssh_key(DEFAULT_SSH_KEY)
                if error:
                    p.info(f"Não foi possível gerar a chave: {error}")
                else:
                    p.info(f"Chave gerada. A chave privada fica em {DEFAULT_SSH_KEY}; não a compartilhe.")
        path = p.ask("Arquivo da chave pública SSH", default, validate=_validate_key_file)
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            return fh.read().strip()

    # ---- 8 ------------------------------------------------------------
    def step_cluster(self) -> None:
        p = self.p
        p.section(8, "Cluster OKE")
        if not p.confirm("Criar o cluster OKE agora? (não = somente a fundação de rede)", True):
            self.cfg["cluster"] = {"enabled": False}
            return
        versions = sorted(self.gw.kubernetes_versions(), key=_version_tuple, reverse=True)
        p.info(f"Versões do Kubernetes disponíveis em {self.cfg['region']}:")
        options = [(f"{v}{'  (mais recente)' if i == 0 else ''}", v) for i, v in enumerate(versions)]
        version = p.choose("Versão:", options)
        cluster: Dict[str, Any] = {"enabled": True, "kubernetes_version": version}
        cluster["name"] = p.ask("Nome do cluster", self.cfg["deployment"])
        cluster["type"] = p.choose(
            "Tipo do cluster:",
            [
                ("Basic: sem custo de control plane", "BASIC_CLUSTER"),
                ("Enhanced: cobrado por cluster; virtual nodes, add-ons gerenciados e SLA", "ENHANCED_CLUSTER"),
            ],
        )
        if self._api_public is not None:
            cluster["public_api_endpoint"] = bool(self._api_public)
        if self.cfg["cni"] == C.CNI_FLANNEL:
            cluster["pods_cidr"] = p.ask("CIDR overlay dos pods (não pode sobrepor a VCN)", "10.244.0.0/16",
                                         validate=lambda c: None if netcalc.is_valid(c) else "CIDR inválido")
        cluster["services_cidr"] = p.ask("CIDR dos Services Kubernetes", "10.96.0.0/16",
                                         validate=lambda c: None if netcalc.is_valid(c) else "CIDR inválido")
        self.cfg["cluster"] = cluster

    # ---- 9 ------------------------------------------------------------
    def step_node_pool(self) -> None:
        p = self.p
        if not self.cfg["cluster"].get("enabled"):
            return
        p.section(9, "Node pool")
        p.info("Os padrões são o mínimo funcional (1 node, 1 OCPU, 8 GB); ajuste conforme a carga.")
        name = p.ask("Nome do node pool", f"{self.cfg['cluster']['name']}-np1",
                     validate=lambda n: None if len(n) <= 255 else "Até 255 caracteres")
        available = set(self.gw.node_shapes())
        options = [(f"{s}: {d}", s) for s, d in RECOMMENDED_SHAPES if not available or s in available]
        options.append(("Outro (digitar)", None))
        shape = p.choose("Shape dos nodes:", options) or p.ask(
            "Shape", validate=lambda s: None if not available or s in available else "Shape não suportado pelo OKE na região"
        )
        pool: Dict[str, Any] = {"name": name, "shape": shape}
        if shape.endswith(".Flex"):
            pool["ocpus"] = _number(p.ask("OCPUs por node (1 OCPU = 2 vCPUs)", "1", validate=_positive))
            pool["memory_gbs"] = _number(p.ask("Memória (GB) por node", "8", validate=_positive))
        pool["size"] = int(p.ask("Quantidade de nodes", "1",
                                 validate=lambda n: None if n.isdigit() else "Informe um número"))
        if pool["size"] < 3:
            p.info("Com menos de 3 nodes não há alta disponibilidade entre ADs; para produção use 3 ou mais.")
        if self.cfg["cni"] == C.CNI_NATIVE:
            pool["max_pods_per_node"] = int(p.ask("Máximo de pods por node (1-110)", "31",
                                                  validate=lambda n: None if n.isdigit() and 1 <= int(n) <= 110 else "Entre 1 e 110"))
        if self._ssh_key:
            pool["ssh_public_key"] = self._ssh_key
        self.cfg["node_pools"] = {"np1": pool}


# ---------------------------------------------------------------------------
def _validate_vcn_cidr(cidr: str) -> Optional[str]:
    if not netcalc.is_valid(cidr):
        return "CIDR inválido (ex.: 10.0.0.0/16)"
    prefix = netcalc.parse(cidr).prefixlen
    if not 16 <= prefix <= 30:
        return "A OCI aceita VCNs de /16 a /30"
    if prefix > 24:
        return "Pequeno demais para um cluster OKE; use /24 ou maior (recomendado /16)"
    return None


def _validate_ssh_cidrs(text: str) -> Optional[str]:
    error = _validate_cidrs(text)
    if error:
        return error
    if C.ANYWHERE in _cidr_list(text):
        return "SSH a partir de 0.0.0.0/0 não é permitido"
    return None


DEFAULT_SSH_KEY = "~/.ssh/id_rsa"


def generate_ssh_key(private_path: str) -> Optional[str]:
    """Run ssh-keygen (RSA 4096, no passphrase). Returns an error message or None."""
    full = os.path.expanduser(private_path)
    if os.path.exists(full):
        return f"{private_path} já existe"
    if not shutil.which("ssh-keygen"):
        return "ssh-keygen não está instalado"
    os.makedirs(os.path.dirname(full), mode=0o700, exist_ok=True)
    result = subprocess.run(
        ["ssh-keygen", "-q", "-t", "rsa", "-b", "4096", "-N", "", "-f", full],
        capture_output=True, text=True, check=False,
    )
    return None if result.returncode == 0 else (result.stderr.strip() or "ssh-keygen falhou")


def _validate_key_file(path: str) -> Optional[str]:
    full = os.path.expanduser(path)
    if not os.path.isfile(full):
        return f"Arquivo não encontrado: {path}"
    with open(full, encoding="utf-8") as fh:
        if not fh.read().startswith(("ssh-", "ecdsa-")):
            return "Não parece uma chave pública OpenSSH"
    return None


def _positive(text: str) -> Optional[str]:
    try:
        return None if float(text) > 0 else "Informe um número positivo"
    except ValueError:
        return "Informe um número"


def _number(text: str):
    value = float(text)
    return int(value) if value.is_integer() else value


def render_yaml(cfg: Dict[str, Any]) -> str:
    header = (
        f"# Gerado por 'oke-foundation wizard' em {time.strftime('%Y-%m-%d %H:%M')}.\n"
        "# Revise e ajuste à vontade; depois: oke-foundation plan -c <arquivo>\n"
        "# Referência de todas as opções: oke-foundation init -o -\n\n"
    )
    order = ["deployment", "instance_id", "region", "compartment_ocid", "cni", "network", "security", "access", "cluster",
             "node_pools", "freeform_tags"]
    ordered = {k: cfg[k] for k in order if k in cfg}
    return header + yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _first_line(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    return (text[0] if text else type(exc).__name__)[:160]
