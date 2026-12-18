"""Configuration file: loading (strict, rejects unknown keys) and static validation.

Static validation needs no OCI access. Checks that depend on what exists in the
tenancy live in discovery.validate_online().
"""
from __future__ import annotations

import dataclasses
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

import yaml

from . import keys, netcalc
from .model import ConfigError, Findings

CNI_FLANNEL = "FLANNEL_OVERLAY"
CNI_NATIVE = "OCI_VCN_IP_NATIVE"
CNI_TYPES = (CNI_FLANNEL, CNI_NATIVE)
NETWORK_MODES = ("create", "extend", "existing")
CLUSTER_TYPES = ("BASIC_CLUSTER", "ENHANCED_CLUSTER")
SECURITY_LIST_MODES = ("none", "stateful", "stateless")
SUBNET_ROLES = ("api", "workers", "pods", "lb")
REQUIRED_ROLES = ("api", "workers", "lb")
ANYWHERE = "0.0.0.0/0"
CAPACITY_HEADROOM = 1.2

_OCID = re.compile(r"^ocid1\.[a-z0-9]+\.[a-z0-9-]+\.[a-z0-9-]*(\.[a-z0-9_-]+)+$")
_DEPLOYMENT = re.compile(r"^[a-z][a-z0-9-]{1,29}$")
_DNS_LABEL = re.compile(r"^[a-z][a-z0-9]{0,14}$")
_K8S_VERSION = re.compile(r"^v\d+\.\d+\.\d+$")
_INSTANCE_ID = re.compile(r"^[a-z0-9]{8}$")


def new_instance_id() -> str:
    """8 chars, starting with a letter so YAML never reads it as a number."""
    return secrets.choice("abcdefghijklmnopqrstuvwxyz") + secrets.token_hex(4)[:7]


@dataclass
class SubnetSpec:
    cidr: str
    public: bool = False
    dns_label: Optional[str] = None
    name: Optional[str] = None  # default: <deployment>-sn-<papel>


@dataclass
class NetworkConfig:
    mode: str = "create"
    compartment_ocid: Optional[str] = None  # default: top-level compartment_ocid
    vcn_cidrs: List[str] = field(default_factory=lambda: ["10.0.0.0/16"])
    vcn_dns_label: Optional[str] = None
    vcn_name: Optional[str] = None  # create; default: <deployment>-vcn
    vcn_ocid: Optional[str] = None  # extend
    create_missing_gateways: bool = False  # extend
    # extend: papéis reaproveitados (os demais são criados); existing: todos os papéis
    existing_subnets: Dict[str, str] = field(default_factory=dict)
    subnets: Dict[str, SubnetSpec] = field(default_factory=dict)


@dataclass
class SecurityConfig:
    nsgs: bool = True  # NSGs por papel (recomendado)
    security_lists: str = "none"  # none | stateful | stateless (só nas subnets criadas)


@dataclass
class AccessConfig:
    api_allowed_cidrs: List[str] = field(default_factory=list)
    allow_public_api_from_anywhere: bool = False
    lb_allowed_cidrs: List[str] = field(default_factory=lambda: [ANYWHERE])
    lb_allowed_ports: List[int] = field(default_factory=lambda: [80, 443])
    worker_ssh_allowed_cidrs: List[str] = field(default_factory=list)
    workers_internet_egress: bool = True


@dataclass
class ClusterConfig:
    enabled: bool = True
    name: Optional[str] = None
    compartment_ocid: Optional[str] = None
    kubernetes_version: str = "latest"
    type: str = "BASIC_CLUSTER"
    public_api_endpoint: bool = False
    pods_cidr: str = "10.244.0.0/16"  # FLANNEL_OVERLAY only
    services_cidr: str = "10.96.0.0/16"
    kms_key_ocid: Optional[str] = None


@dataclass
class NodePoolConfig:
    shape: str
    name: Optional[str] = None  # nome no OCI; padrão: <cluster>-<chave>
    size: int = 1  # mínimo; use 3 ou mais para alta disponibilidade
    ocpus: Optional[float] = None
    memory_gbs: Optional[float] = None
    availability_domains: List[Union[int, str]] = field(default_factory=list)
    max_pods_per_node: int = 31  # OCI_VCN_IP_NATIVE only
    boot_volume_gbs: Optional[int] = None
    image_ocid: Optional[str] = None
    labels: Dict[str, str] = field(default_factory=dict)
    ssh_public_key: Optional[str] = None
    # Alternative to ssh_public_key: a .pub file, e.g. ~/.oke-foundation/auth/<deployment>/id_rsa.pub
    ssh_public_key_file: Optional[str] = None
    # IMDSv2 only: turns off the legacy (v1) instance metadata endpoints on the nodes
    disable_legacy_imds: bool = True


@dataclass
class Config:
    deployment: str
    region: str
    compartment_ocid: str
    cni: str
    # Identificador único desta configuração (gerado pelo wizard/init). Distingue
    # implantações com o mesmo nome; quem compartilha o arquivo compartilha a posse.
    instance_id: Optional[str] = None
    network: NetworkConfig = field(default_factory=NetworkConfig)
    access: AccessConfig = field(default_factory=AccessConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    cluster: ClusterConfig = field(default_factory=ClusterConfig)
    node_pools: Dict[str, NodePoolConfig] = field(default_factory=dict)
    freeform_tags: Dict[str, str] = field(default_factory=dict)

    # --- derived values -------------------------------------------------
    @property
    def network_compartment(self) -> str:
        return self.network.compartment_ocid or self.compartment_ocid

    @property
    def cluster_compartment(self) -> str:
        return self.cluster.compartment_ocid or self.compartment_ocid

    @property
    def cluster_name(self) -> str:
        return self.cluster.name or self.deployment

    @property
    def is_native(self) -> bool:
        return self.cni == CNI_NATIVE

    def roles(self) -> List[str]:
        """Subnet roles this deployment needs."""
        return [r for r in SUBNET_ROLES if r != "pods" or self.is_native]

    def reused_roles(self) -> List[str]:
        """Roles served by pre-existing subnets."""
        if self.network.mode == "create":
            return []
        return [r for r in self.roles() if r in self.network.existing_subnets]

    def created_roles(self) -> List[str]:
        """Roles whose subnets this tool creates."""
        if self.network.mode == "existing":
            return []
        return [r for r in self.roles() if r not in self.reused_roles()]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def _build(cls, data: Any, path: str):
    if not isinstance(data, dict):
        raise ConfigError(f"'{path}' deve ser um objeto (mapa chave: valor)")
    known = {f.name: f for f in dataclasses.fields(cls)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ConfigError(f"Chave(s) desconhecida(s) em '{path}': {', '.join(unknown)}")
    kwargs = {}
    for name, value in data.items():
        if value is None:
            continue
        sub = f"{path}.{name}" if path else name
        if cls is NetworkConfig and name == "subnets":
            if not isinstance(value, dict):
                raise ConfigError(f"'{sub}' deve ser um mapa papel -> subnet")
            kwargs[name] = {k: _build(SubnetSpec, v, f"{sub}.{k}") for k, v in value.items()}
        elif cls is Config and name == "node_pools":
            if not isinstance(value, dict):
                raise ConfigError(f"'{sub}' deve ser um mapa nome -> node pool")
            kwargs[name] = {k: _build(NodePoolConfig, v, f"{sub}.{k}") for k, v in value.items()}
        elif cls is Config and name in ("network", "access", "security", "cluster"):
            nested = {
                "network": NetworkConfig,
                "access": AccessConfig,
                "security": SecurityConfig,
                "cluster": ClusterConfig,
            }[name]
            kwargs[name] = _build(nested, value, sub)
        else:
            kwargs[name] = value
    missing = [
        f.name
        for f in known.values()
        if f.name not in kwargs
        and f.default is dataclasses.MISSING
        and f.default_factory is dataclasses.MISSING  # type: ignore[misc]
    ]
    if missing:
        raise ConfigError(f"Chave(s) obrigatória(s) ausente(s) em '{path or 'raiz'}': {', '.join(missing)}")
    return cls(**kwargs)


def from_dict(data: Dict[str, Any]) -> Config:
    if data.get("instance_id") is not None:
        data = dict(data, instance_id=str(data["instance_id"]))
    cfg = _build(Config, data, "")
    for pool in cfg.node_pools.values():
        if pool.ssh_public_key_file and not pool.ssh_public_key:
            pool.ssh_public_key, _ = keys.read_public_key(pool.ssh_public_key_file)  # errors: validate_static
    net = cfg.network
    if net.mode in ("create", "extend") and not net.subnets and not net.existing_subnets:
        cfg.network.subnets = default_subnets(cfg.network.vcn_cidrs[0] if cfg.network.mode == "create" else None)
    return cfg


def load(path: str) -> Config:
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        raise ConfigError(f"Arquivo de configuração não encontrado: {path}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML inválido em {path}: {exc}") from None
    return from_dict(data)


def default_subnets(vcn_cidr: Optional[str]) -> Dict[str, SubnetSpec]:
    """Default layout for a /16 VCN. Only applied when no subnets are given."""
    if vcn_cidr is None or netcalc.parse(vcn_cidr).prefixlen != 16:
        return {}
    base = netcalc.parse(vcn_cidr).network_address
    o = str(base).split(".")
    p = f"{o[0]}.{o[1]}"
    return {
        "api": SubnetSpec(cidr=f"{p}.0.0/28"),
        "lb": SubnetSpec(cidr=f"{p}.1.0/24", public=True),
        "workers": SubnetSpec(cidr=f"{p}.16.0/20"),
        "pods": SubnetSpec(cidr=f"{p}.64.0/18"),
    }


# ---------------------------------------------------------------------------
# Static validation
# ---------------------------------------------------------------------------
def _check_ocid(findings: Findings, value: Optional[str], kind: str, label: str) -> None:
    if value is None:
        return
    if not _OCID.match(value) or not value.startswith(f"ocid1.{kind}."):
        findings.error(f"{label}: OCID de '{kind}' inválido: {value}")


def _check_cidrs(findings: Findings, cidrs: List[str], label: str) -> List[str]:
    good = []
    for c in cidrs:
        if netcalc.is_valid(c):
            good.append(c)
        else:
            findings.error(f"{label}: CIDR inválido '{c}'")
    return good


def validate_static(cfg: Config) -> Findings:
    f = Findings()
    net, acc, cl = cfg.network, cfg.access, cfg.cluster

    if not _DEPLOYMENT.match(cfg.deployment):
        f.error("deployment: use 2-30 caracteres minúsculos, dígitos ou '-', começando por letra")
    if cfg.instance_id is None:
        f.error(
            f"instance_id ausente. Adicione ao arquivo a linha 'instance_id: {new_instance_id()}' "
            "(identificador único desta implantação; mantenha-o enquanto ela existir)"
        )
    elif not _INSTANCE_ID.match(str(cfg.instance_id)):
        f.error("instance_id: use 8 caracteres minúsculos ou dígitos (ex.: 3fa9c2d1)")
    if cfg.cni not in CNI_TYPES:
        f.error(f"cni: valor '{cfg.cni}' inválido; use {' ou '.join(CNI_TYPES)}")
    if net.mode not in NETWORK_MODES:
        f.error(f"network.mode: valor '{net.mode}' inválido; use {', '.join(NETWORK_MODES)}")
    if cl.type not in CLUSTER_TYPES:
        f.error(f"cluster.type: valor '{cl.type}' inválido; use {' ou '.join(CLUSTER_TYPES)}")

    for value, label in (
        (cfg.compartment_ocid, "compartment_ocid"),
        (net.compartment_ocid, "network.compartment_ocid"),
        (cl.compartment_ocid, "cluster.compartment_ocid"),
    ):
        if value and value.startswith("ocid1.tenancy."):
            f.error(f"{label}: não use o compartment raiz (tenancy); crie um compartment dedicado")
        else:
            _check_ocid(f, value, "compartment", label)
    _check_ocid(f, cl.kms_key_ocid, "key", "cluster.kms_key_ocid")

    # --- network mode specifics --------------------------------------
    if net.mode == "create":
        vcn_cidrs = _check_cidrs(f, net.vcn_cidrs, "network.vcn_cidrs")
        if not net.vcn_cidrs:
            f.error("network.vcn_cidrs: informe ao menos um CIDR")
        if net.vcn_dns_label and not _DNS_LABEL.match(net.vcn_dns_label):
            f.error("network.vcn_dns_label: até 15 caracteres alfanuméricos minúsculos, começando por letra")
        _validate_subnet_specs(f, cfg)
        if vcn_cidrs and f.ok:
            validate_layout(
                f,
                cfg,
                vcn_cidrs,
                {r: s.cidr for r, s in net.subnets.items() if r in cfg.roles()},
            )
    elif net.mode == "extend":
        if not net.vcn_ocid:
            f.error("network.vcn_ocid: obrigatório no modo 'extend'")
        _check_ocid(f, net.vcn_ocid, "vcn", "network.vcn_ocid")
        _validate_existing_subnets(f, cfg)
        _validate_subnet_specs(f, cfg)
    elif net.mode == "existing":
        for role in cfg.roles():
            if role not in net.existing_subnets:
                f.error(f"network.existing_subnets.{role}: obrigatório no modo 'existing' com CNI {cfg.cni}")
        _validate_existing_subnets(f, cfg)
        if net.subnets:
            f.warn("network.subnets é ignorado no modo 'existing'")
    if net.mode == "create" and net.existing_subnets:
        f.error("network.existing_subnets não se aplica ao modo 'create' (use 'extend' para reaproveitar subnets)")
    if net.vcn_name and net.mode != "create":
        f.warn("network.vcn_name só se aplica ao modo 'create'")

    # --- security -----------------------------------------------------------
    sec = cfg.security
    if sec.security_lists not in SECURITY_LIST_MODES:
        f.error(f"security.security_lists: valor '{sec.security_lists}' inválido; use {', '.join(SECURITY_LIST_MODES)}")
    elif not sec.nsgs and sec.security_lists == "none":
        if cfg.created_roles():
            f.error(
                "security: com nsgs: false e security_lists: none as subnets criadas não teriam regras "
                "e o cluster não funcionaria. Habilite NSGs ou Security Lists"
            )
        else:
            f.warn("security: sem NSGs; valem apenas as Security Lists já associadas às subnets existentes")
    if sec.security_lists != "none" and not cfg.created_roles():
        f.warn("security.security_lists só é aplicada a subnets criadas pela ferramenta; aqui nenhuma será criada")
    if sec.security_lists == "stateless":
        f.warn(
            "Security Lists stateless exigem regras de retorno explícitas; elas são geradas automaticamente "
            "e liberam o tráfego de resposta de forma ampla. Prefira 'stateful' salvo exigência específica"
        )

    # --- access ----------------------------------------------------------
    _check_cidrs(f, acc.api_allowed_cidrs, "access.api_allowed_cidrs")
    _check_cidrs(f, acc.lb_allowed_cidrs, "access.lb_allowed_cidrs")
    _check_cidrs(f, acc.worker_ssh_allowed_cidrs, "access.worker_ssh_allowed_cidrs")
    if ANYWHERE in acc.api_allowed_cidrs and not acc.allow_public_api_from_anywhere:
        f.error(
            "access.api_allowed_cidrs contém 0.0.0.0/0: a API Kubernetes ficaria aberta para a internet. "
            "Restrinja os CIDRs ou defina access.allow_public_api_from_anywhere: true"
        )
    if ANYWHERE in acc.worker_ssh_allowed_cidrs:
        f.error("access.worker_ssh_allowed_cidrs: SSH a partir de 0.0.0.0/0 não é permitido")
    for port in acc.lb_allowed_ports:
        if not isinstance(port, int) or not 1 <= port <= 65535:
            f.error(f"access.lb_allowed_ports: porta inválida '{port}'")

    # --- cluster -----------------------------------------------------------
    if cl.enabled:
        if cl.kubernetes_version != "latest" and not _K8S_VERSION.match(cl.kubernetes_version):
            f.error("cluster.kubernetes_version: use 'latest' ou o formato vX.Y.Z (ex.: v1.34.1)")
        if cl.public_api_endpoint and "api" in cfg.created_roles():
            api = net.subnets.get("api")
            if api and not api.public:
                f.error("cluster.public_api_endpoint: true exige network.subnets.api.public: true")
        if cl.public_api_endpoint and not acc.api_allowed_cidrs:
            f.warn(
                "Endpoint público da API sem access.api_allowed_cidrs: ninguém de fora da VCN conseguirá acessá-lo"
            )
        for label, cidr in (("cluster.services_cidr", cl.services_cidr), ("cluster.pods_cidr", cl.pods_cidr)):
            if not netcalc.is_valid(cidr):
                f.error(f"{label}: CIDR inválido '{cidr}'")
        if not cfg.node_pools:
            f.warn("Nenhum node pool definido: o cluster será criado sem nodes")
        for name, pool in cfg.node_pools.items():
            _validate_pool(f, cfg, name, pool)
    elif cfg.node_pools:
        f.warn("node_pools é ignorado porque cluster.enabled é false")

    return f


def _validate_existing_subnets(f: Findings, cfg: Config) -> None:
    for role, ocid in cfg.network.existing_subnets.items():
        if role not in SUBNET_ROLES:
            f.error(f"network.existing_subnets: papel desconhecido '{role}'")
        _check_ocid(f, ocid, "subnet", f"network.existing_subnets.{role}")
        if role in cfg.network.subnets and cfg.network.mode == "extend":
            f.error(f"subnet '{role}' está em network.subnets e em network.existing_subnets; escolha um")


def _validate_subnet_specs(f: Findings, cfg: Config) -> None:
    subnets = cfg.network.subnets
    for role in subnets:
        if role not in SUBNET_ROLES:
            f.error(f"network.subnets: papel desconhecido '{role}' (use {', '.join(SUBNET_ROLES)})")
    for role in cfg.created_roles():
        if role not in subnets:
            f.error(f"network.subnets.{role}: obrigatória para CNI {cfg.cni} (ou reaproveite em existing_subnets)")
    if "pods" in subnets and not cfg.is_native:
        f.warn("network.subnets.pods é ignorada com FLANNEL_OVERLAY (os pods usam a rede overlay)")
    for role, spec in subnets.items():
        if not netcalc.is_valid(spec.cidr):
            f.error(f"network.subnets.{role}.cidr: CIDR inválido '{spec.cidr}'")
        if spec.dns_label and not _DNS_LABEL.match(spec.dns_label):
            f.error(f"network.subnets.{role}.dns_label: até 15 caracteres alfanuméricos minúsculos")
        if spec.name is not None and not 1 <= len(spec.name) <= 255:
            f.error(f"network.subnets.{role}.name: entre 1 e 255 caracteres")
    for role in ("workers", "pods"):
        if role in subnets and subnets[role].public:
            f.warn(f"network.subnets.{role} pública: recomenda-se subnet privada para {role}")


def _validate_pool(f: Findings, cfg: Config, name: str, pool: NodePoolConfig) -> None:
    label = f"node_pools.{name}"
    if not re.match(r"^[a-z][a-z0-9-]{0,30}$", name):
        f.error(f"{label}: nome deve ter até 31 caracteres minúsculos, dígitos ou '-'")
    if pool.size < 0:
        f.error(f"{label}.size: deve ser >= 0")
    if pool.name is not None and not 1 <= len(pool.name.strip()) <= 255:
        f.error(f"{label}.name: entre 1 e 255 caracteres")
    if pool.shape.endswith(".Flex") and (not pool.ocpus or not pool.memory_gbs):
        f.error(f"{label}: shapes Flex exigem ocpus e memory_gbs")
    if cfg.is_native and not 1 <= pool.max_pods_per_node <= 110:
        f.error(f"{label}.max_pods_per_node: deve estar entre 1 e 110")
    if pool.boot_volume_gbs is not None and pool.boot_volume_gbs < 50:
        f.error(f"{label}.boot_volume_gbs: mínimo de 50 GB")
    _check_ocid(f, pool.image_ocid, "image", f"{label}.image_ocid")
    if pool.ssh_public_key_file:
        key, error = keys.read_public_key(pool.ssh_public_key_file)
        if error:
            f.error(f"{label}.ssh_public_key_file: {error}")
        elif pool.ssh_public_key and pool.ssh_public_key.strip() != key:
            f.error(f"{label}: use ssh_public_key ou ssh_public_key_file, não os dois")
    if pool.ssh_public_key and not pool.ssh_public_key.startswith(("ssh-", "ecdsa-")):
        f.error(f"{label}.ssh_public_key: informe o conteúdo da chave pública (ssh-rsa/ssh-ed25519 ...)")
    if pool.ssh_public_key and not cfg.access.worker_ssh_allowed_cidrs:
        f.warn(f"{label}: ssh_public_key definida, mas access.worker_ssh_allowed_cidrs está vazio (sem regra de SSH)")


def validate_layout(f: Findings, cfg: Config, vcn_cidrs: List[str], subnet_cidrs: Dict[str, str]) -> None:
    """CIDR layout checks shared by every network mode (static or after discovery)."""
    for role, cidr in subnet_cidrs.items():
        if not netcalc.contained_in_any(cidr, vcn_cidrs):
            f.error(f"subnet '{role}' ({cidr}) não está contida nos CIDRs da VCN ({', '.join(vcn_cidrs)})")
    pair = netcalc.first_overlap(sorted(subnet_cidrs.items()))
    if pair:
        f.error(f"subnets '{pair[0]}' e '{pair[1]}' têm CIDRs sobrepostos")

    cl = cfg.cluster
    if cl.enabled and netcalc.is_valid(cl.services_cidr):
        k8s_ranges = [("cluster.services_cidr", cl.services_cidr)]
        if not cfg.is_native and netcalc.is_valid(cl.pods_cidr):
            k8s_ranges.append(("cluster.pods_cidr", cl.pods_cidr))
        for label, cidr in k8s_ranges:
            for vcn_cidr in vcn_cidrs:
                if netcalc.overlaps(cidr, vcn_cidr):
                    f.error(f"{label} ({cidr}) sobrepõe o CIDR da VCN ({vcn_cidr})")
        if len(k8s_ranges) == 2 and netcalc.overlaps(k8s_ranges[0][1], k8s_ranges[1][1]):
            f.error("cluster.pods_cidr e cluster.services_cidr se sobrepõem")

    # Capacity
    if cl.enabled and cfg.node_pools:
        nodes = sum(p.size for p in cfg.node_pools.values())
        if "workers" in subnet_cidrs:
            _capacity(f, "workers", subnet_cidrs["workers"], nodes, "nodes")
        if cfg.is_native and "pods" in subnet_cidrs:
            pod_ips = sum(p.size * p.max_pods_per_node for p in cfg.node_pools.values())
            _capacity(f, "pods", subnet_cidrs["pods"], pod_ips, "IPs de pods (size x max_pods_per_node)")


def _capacity(f: Findings, role: str, cidr: str, needed: int, what: str) -> None:
    available = netcalc.usable_ips(cidr)
    if available < needed:
        f.error(f"subnet '{role}' ({cidr}) tem {available} IPs utilizáveis; são necessários {needed} {what}")
    elif available < needed * CAPACITY_HEADROOM:
        f.warn(
            f"subnet '{role}' ({cidr}) tem {available} IPs para {needed} {what}: "
            f"folga menor que {int((CAPACITY_HEADROOM - 1) * 100)}% para scaling e rolling updates"
        )
