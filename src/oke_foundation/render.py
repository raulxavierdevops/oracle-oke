"""Human readable output (plan, findings, outputs)."""
from __future__ import annotations

import os
import sys
from typing import Dict, List, Optional

from . import keys
from . import planner as P
from .config import Config
from .model import Findings, Snapshot

_COLORS = {"green": "32", "yellow": "33", "red": "31", "cyan": "36", "dim": "2", "bold": "1"}
_use_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def set_color(enabled: bool) -> None:
    global _use_color
    _use_color = enabled


def c(text: str, color: str) -> str:
    if not _use_color:
        return text
    return f"\033[{_COLORS[color]}m{text}\033[0m"


SYMBOL = {
    P.CREATE: ("+", "green"),
    P.UPDATE: ("~", "yellow"),
    P.DELETE: ("-", "red"),
    P.NOOP: ("=", "dim"),
    P.EXISTING: ("·", "cyan"),
}


def findings(f: Findings) -> List[str]:
    lines = [c("  ERRO  ", "red") + e for e in f.errors]
    lines += [c("  AVISO ", "yellow") + w for w in f.warnings]
    return lines


def plan(p: P.Plan, cfg: Config, verbose: bool = False) -> str:
    lines = [
        c(f"Plano da implantação '{cfg.deployment}'", "bold")
        + f"  (região {cfg.region}, CNI {cfg.cni}, rede '{cfg.network.mode}', "
        + f"cluster {'sim' if cfg.cluster.enabled else 'não'})",
        "",
    ]
    width = max((len(a.address) for a in p.actions), default=10) + 2
    for a in p.actions:
        sym, color = SYMBOL[a.op]
        label = {P.EXISTING: "(existente, não gerenciado)", P.NOOP: "(sem alteração)"}.get(a.op, "")
        detail = "; ".join(a.changes) if a.changes else label
        lines.append(f"  {c(sym, color)} {a.address:<{width}} {a.name:<34} {c(detail, 'dim') if a.op in (P.NOOP, P.EXISTING) else detail}")
        if verbose and a.resource is not None and a.kind == "nsg" and a.op in (P.CREATE, P.UPDATE):
            for rule in a.resource.attrs["rules"]:
                lines.append(c(f"        {rule.summary()}", "dim"))
    lines.append("")
    lines.append(
        f"Resumo: {c(str(p.count(P.CREATE)), 'green')} a criar, {c(str(p.count(P.UPDATE)), 'yellow')} a alterar, "
        f"{c(str(p.count(P.DELETE)), 'red')} a remover, {p.count(P.NOOP)} sem alteração, "
        f"{p.count(P.EXISTING)} existente(s) apenas referenciado(s)."
    )
    return "\n".join(lines)


def destroy_list(snaps: List[Snapshot]) -> str:
    width = max((len(s.address or s.id) for s in snaps), default=10) + 2
    return "\n".join(f"  {c('-', 'red')} {(s.address or s.id):<{width}} {s.name}" for s in snaps)


def outputs(cfg: Config, ids: Dict[str, str], cluster_public: Optional[bool] = None) -> str:
    lines = [c("Saídas", "bold")]
    for addr in sorted(ids):
        lines.append(f"  {addr:<28} {ids[addr]}")
    cluster_id = ids.get("cluster.main")
    if cluster_id:
        endpoint = "PUBLIC_ENDPOINT" if (cluster_public if cluster_public is not None else cfg.cluster.public_api_endpoint) else "PRIVATE_ENDPOINT"
        lines += [
            "",
            "Para gerar o kubeconfig:",
            f"  oci ce cluster create-kubeconfig --cluster-id {cluster_id} --region {cfg.region} \\",
            f"    --file $HOME/.kube/config --token-version 2.0.0 --kube-endpoint {endpoint}",
        ]
    ssh = []
    for pool in cfg.node_pools.values():
        private = keys.private_key_for(pool.ssh_public_key_file) if pool.ssh_public_key_file else None
        if private and private not in ssh:
            ssh.append(private)
    if ssh and cluster_id:
        lines += ["", "Acesso SSH aos nodes (de dentro da VCN: rede privada do Cloud Shell ou bastion):"]
        lines += [f"  ssh -i {private} {keys.NODE_USER}@<IP privado do node>" for private in ssh]
        lines.append("  IPs dos nodes: kubectl get nodes -o wide")
    lb_nsg = ids.get("nsg.lb")
    if lb_nsg:
        lines += [
            "",
            "Para aplicar o NSG de load balancer (regras já criadas) num Service do tipo LoadBalancer:",
            f"  metadata.annotations: oci.oraclecloud.com/oci-network-security-groups: \"{lb_nsg}\"",
        ]
    return "\n".join(lines)
