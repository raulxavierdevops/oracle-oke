"""Command line interface: oke-foundation <command>."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Callable, List, Optional

from . import __version__, auth, discovery, executor, keys, limits
from . import config as C
from . import desired as D
from . import planner as P
from . import render as out
from .discovery import _version_tuple
from .gateway import CloudGateway, oci_error_hint
from .model import Findings, OkeFoundationError

STATE_DIR = ".oke-foundation"
EXIT_OK, EXIT_ERROR, EXIT_INVALID, EXIT_ABORTED, EXIT_CHANGES = 0, 1, 2, 3, 4

GatewayFactory = Callable[[argparse.Namespace, str], CloudGateway]  # (args, region)


def _log(msg: str) -> None:
    print(msg, flush=True)


def _quiet(_: str) -> None:
    pass


def default_gateway(args: argparse.Namespace, region: str) -> CloudGateway:
    from .oci_gateway import OciGateway

    oci_config, signer, tenancy = auth.build(args.auth, region, args.oci_config, args.profile)
    return OciGateway(oci_config, signer=signer, tenancy_id=tenancy)


# ---------------------------------------------------------------------------
def _print_findings(f: Findings) -> None:
    for line in out.findings(f):
        print(line, file=sys.stderr)


def _load(args) -> C.Config:
    cfg = C.load(args.config)
    f = C.validate_static(cfg)
    _print_findings(f)
    if not f.ok:
        raise SystemExit(EXIT_INVALID)
    return cfg


def _prepare(args, cfg: C.Config, gw: CloudGateway, log):
    inv = discovery.discover(cfg, gw, log)
    f = discovery.validate_online(cfg, inv)
    if not f.ok:
        _print_findings(f)
        raise SystemExit(EXIT_INVALID)
    plan = P.make_plan(D.build(cfg, inv), inv)
    plan.findings.extend(f)
    plan.findings.extend(limits.check(plan, gw))
    return inv, plan


def _confirm(prompt: str, expected: str) -> bool:
    try:
        answer = input(f"{prompt} ")
    except EOFError:
        return False
    return answer.strip() == expected


def _state_path(cfg: C.Config) -> str:
    return os.path.join(STATE_DIR, f"{cfg.deployment}.json")


def write_private(path: str, text: str) -> None:
    """Write a file readable only by its owner (configs and records hold the tenancy's OCIDs)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(path, 0o600)  # also when the file already existed with wider permissions
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def warn_if_trackable(path: str) -> None:
    """Warn when a file with OCIDs sits in a Git work tree without being ignored."""
    folder = os.path.dirname(os.path.abspath(path))
    try:
        inside = subprocess.run(["git", "-C", folder, "rev-parse", "--is-inside-work-tree"],
                                capture_output=True, text=True, check=False)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return
        ignored = subprocess.run(["git", "-C", folder, "check-ignore", "-q", os.path.abspath(path)],
                                 capture_output=True, check=False)
    except OSError:  # git not installed
        return
    if ignored.returncode == 1:
        print(
            out.c("  AVISO ", "yellow")
            + f"{path} está num repositório Git e não é ignorado pelo .gitignore. Ele contém OCIDs da sua "
            "tenancy: não faça commit dele (adicione-o ao .gitignore ou grave fora do repositório).",
            file=sys.stderr,
        )


def _write_state(cfg: C.Config, ids) -> str:
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    path = _state_path(cfg)
    write_private(
        path,
        json.dumps(
            {
                "deployment": cfg.deployment,
                "region": cfg.region,
                "cni": cfg.cni,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "resources": dict(sorted(ids.items())),
            },
            indent=2,
        ),
    )
    warn_if_trackable(path)
    return path


# ---------------------------------------------------------------------------
def cmd_init(args, _factory) -> int:
    template_path = os.path.join(os.path.dirname(__file__), "templates", "config.example.yaml")
    with open(template_path, encoding="utf-8") as fh:
        template = fh.read().replace("instance_id: a1b2c3d4", f"instance_id: {C.new_instance_id()}")
    if args.output == "-":
        sys.stdout.write(template)
        return EXIT_OK
    if os.path.exists(args.output) and not args.force:
        print(f"{args.output} já existe (use --force para sobrescrever)", file=sys.stderr)
        return EXIT_ERROR
    write_private(args.output, template)
    warn_if_trackable(args.output)
    print(f"Configuração de exemplo gravada em {args.output}. Edite-a e rode: oke-foundation plan -c {args.output}")
    return EXIT_OK


def _region_for(args) -> str:
    if getattr(args, "region", None):
        return args.region
    if os.path.exists(args.config):
        return C.load(args.config).region
    method = auth.detect_method() if args.auth == "auto" else args.auth
    region = auth.default_region(method, args.oci_config, args.profile)
    if not region:
        raise OkeFoundationError("Informe a região com --region (ex.: --region sa-saopaulo-1)")
    return region


def cmd_versions(args, factory) -> int:
    region = _region_for(args)
    gw = factory(args, region)
    versions = sorted(gw.kubernetes_versions(), key=_version_tuple, reverse=True)
    print(f"Versões do Kubernetes disponíveis no OKE em {region}:")
    for i, v in enumerate(versions):
        print(f"  {v}{'  (mais recente)' if i == 0 else ''}")
    return EXIT_OK


def cmd_wizard(args, factory) -> int:
    from .wizard import Prompter, Wizard, WizardAborted, render_yaml

    method = auth.detect_method() if args.auth == "auto" else args.auth
    region_default = auth.default_region(method, args.oci_config, args.profile)
    prompter = Prompter()
    print(out.c("oke-foundation: assistente de configuração", "bold"))
    print("Enter aceita o valor recomendado entre colchetes. Ctrl+C cancela sem criar nada.")
    try:
        data = Wizard(prompter, lambda region: factory(args, region), region_default,
                      auth.DESCRIPTION.get(method, method)).run()
        cfg = C.from_dict(data)
        findings = C.validate_static(cfg)
        print()
        _print_findings(findings)
        path = prompter.ask("Salvar a configuração em", args.output)
        if os.path.exists(path) and not prompter.confirm(f"{path} já existe. Sobrescrever?", False):
            print("Cancelado; nada foi gravado.")
            return EXIT_ABORTED
        write_private(path, render_yaml(data))
        print(f"\nConfiguração gravada em {path}.")
        warn_if_trackable(path)
        if not findings.ok:
            print("Corrija os erros acima no arquivo e rode: oke-foundation plan -c " + path)
            return EXIT_INVALID
        print("Próximos passos (a qualquer momento):")
        print(f"  oke-foundation plan  -c {path}")
        print(f"  oke-foundation apply -c {path}")
        if not prompter.confirm("\nVer o plano agora (a criação ainda pedirá confirmação)?", True):
            return EXIT_OK
    except (WizardAborted, KeyboardInterrupt):
        print("\nAssistente cancelado; nada foi criado.")
        return EXIT_ABORTED
    args.config = path
    args.auto_approve = False
    return cmd_apply(args, factory)


def cmd_validate(args, factory) -> int:
    cfg = _load(args)
    if args.offline:
        print("Configuração válida (validação estática; use sem --offline para validar contra a OCI).")
        return EXIT_OK
    gw = factory(args, cfg.region)
    inv = discovery.discover(cfg, gw, _log if args.verbose else _quiet)
    f = discovery.validate_online(cfg, inv)
    _print_findings(f)
    if not f.ok:
        return EXIT_INVALID
    print("Configuração válida contra a OCI.")
    return EXIT_OK


def cmd_plan(args, factory) -> int:
    cfg = _load(args)
    gw = factory(args, cfg.region)
    _, plan = _prepare(args, cfg, gw, _log if args.verbose else _quiet)
    _print_findings(plan.findings)
    if args.json:
        print(json.dumps(_plan_json(plan), indent=2, ensure_ascii=False))
    else:
        print(out.plan(plan, cfg, verbose=args.verbose))
    if not plan.findings.ok:
        return EXIT_INVALID
    if args.detailed_exitcode and plan.has_changes:
        return EXIT_CHANGES
    return EXIT_OK


def cmd_apply(args, factory) -> int:
    cfg = _load(args)
    gw = factory(args, cfg.region)
    inv, plan = _prepare(args, cfg, gw, _log if args.verbose else _quiet)
    _print_findings(plan.findings)
    print(out.plan(plan, cfg, verbose=args.verbose))
    if not plan.findings.ok:
        return EXIT_INVALID
    if not plan.has_changes:
        print("\nNada a fazer: a infraestrutura já corresponde à configuração.")
        ids = P.known_ids([a.resource for a in plan.actions if a.resource], inv)
        _write_state(cfg, ids)
        print("\n" + out.outputs(cfg, ids))
        return EXIT_OK
    deletions = [a for a in plan.actions if a.op == P.DELETE]
    if deletions:
        print(out.c(f"\nATENÇÃO: este plano REMOVE {len(deletions)} recurso(s):", "red"))
        print(out.destroy_list([a.snapshot for a in deletions]))
        if args.auto_approve and not getattr(args, "allow_delete", False):
            print(
                out.c("Recusado:", "red"),
                "com --auto-approve, remoções só são feitas com --allow-delete.",
                file=sys.stderr,
            )
            return EXIT_INVALID
    if not args.auto_approve:
        if deletions:
            ok = _confirm(
                f"\nO plano remove recursos. Digite o nome da implantação ('{cfg.deployment}') para confirmar:",
                cfg.deployment,
            )
        else:
            ok = _confirm("\nAplicar este plano? Digite 'sim' para confirmar:", "sim")
        if not ok:
            print("Cancelado.")
            return EXIT_ABORTED
    print("\nAplicando...")
    started = time.time()
    try:
        ids = executor.apply(plan, cfg, inv, gw, _log)
    except Exception:
        print(
            out.c("\nA execução falhou. Os recursos já criados estão marcados com tags e serão "
                  "reaproveitados ao rodar 'apply' novamente.", "red"),
            file=sys.stderr,
        )
        raise
    path = _write_state(cfg, ids)
    print(f"\nConcluído em {int(time.time() - started)}s. Registro gravado em {path}\n")
    print(out.outputs(cfg, ids))
    return EXIT_OK


def cmd_destroy(args, factory) -> int:
    cfg = _load(args)
    gw = factory(args, cfg.region)
    inv = discovery.discover(cfg, gw, _log if args.verbose else _quiet)
    for dup in inv.duplicates:
        print(out.c("  AVISO ", "yellow") + f"duplicado também será removido: {dup}", file=sys.stderr)
    if inv.foreign:
        print(out.c("  AVISO ", "yellow") + f"{len(inv.foreign)} recurso(s) com o mesmo nome de implantação, mas "
              "de outra configuração (outro instance_id), NÃO serão removidos", file=sys.stderr)
    snaps = executor.destroy_order(inv)
    if not snaps:
        print(f"Nenhum recurso gerenciado pela implantação '{cfg.deployment}' foi encontrado.")
        return EXIT_OK
    print(out.c(f"Serão REMOVIDOS {len(snaps)} recurso(s) da implantação '{cfg.deployment}':", "red"))
    print(out.destroy_list(snaps))
    print("Recursos não criados por esta ferramenta (VCN/gateways/subnets existentes) não são tocados.")
    if any(s.kind == "subnet" for s in snaps):
        print(
            out.c("Atenção:", "yellow"),
            "load balancers e volumes criados pelo Kubernetes não são removidos pelo cluster; "
            "apague os Services LoadBalancer/PVCs antes, ou a remoção das subnets falhará.",
        )
    if not args.auto_approve and not _confirm(
        f"\nDigite o nome da implantação ('{cfg.deployment}') para confirmar:", cfg.deployment
    ):
        print("Cancelado.")
        return EXIT_ABORTED
    executor.destroy(inv, gw, _log)
    if os.path.exists(_state_path(cfg)):
        os.remove(_state_path(cfg))
    print("\nRemoção concluída.")
    key_dir = keys.auth_dir(cfg.deployment)
    if os.path.isdir(os.path.expanduser(key_dir)):
        print(f"A chave SSH desta implantação continua em {key_dir}/ (não é apagada automaticamente).")
        print(f"Se não for mais usar: rm -r {key_dir}")
    return EXIT_OK


def cmd_output(args, factory) -> int:
    cfg = _load(args)
    gw = factory(args, cfg.region)
    inv = discovery.discover(cfg, gw, _quiet)
    ids = {addr: s.id for addr, s in inv.managed.items()}
    if args.json:
        print(json.dumps(dict(sorted(ids.items())), indent=2))
    else:
        print(out.outputs(cfg, ids))
    return EXIT_OK


def _plan_json(plan: P.Plan) -> dict:
    return {
        "errors": plan.findings.errors,
        "warnings": plan.findings.warnings,
        "actions": [
            {
                "op": a.op,
                "address": a.address,
                "name": a.name,
                "id": (a.snapshot.id if a.snapshot else (a.resource.id if a.resource else None)),
                "changes": a.changes,
            }
            for a in plan.actions
        ],
    }


# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default="oke-foundation.yaml", help="arquivo de configuração YAML")
    common.add_argument("--auth", choices=auth.METHODS, default=os.environ.get("OKEF_AUTH", "auto"),
                        help="método de autenticação OCI (padrão: auto = Cloud Shell ou API key)")
    common.add_argument("--profile", default=os.environ.get("OCI_CLI_PROFILE", "DEFAULT"), help="perfil do ~/.oci/config")
    common.add_argument("--oci-config", default=auth.default_config_file(),
                        help="caminho do arquivo de configuração do OCI CLI")
    common.add_argument("-v", "--verbose", action="store_true", help="mostra etapas e regras de NSG")
    common.add_argument("--no-color", action="store_true", help="desativa cores")

    parser = argparse.ArgumentParser(
        prog="oke-foundation",
        description="Fundação de rede e cluster OKE (Flannel ou OCI VCN-Native) na Oracle Cloud.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="comando")

    p = sub.add_parser("init", help="gera um arquivo de configuração de exemplo")
    p.add_argument("-o", "--output", default="oke-foundation.yaml", help="arquivo de saída ('-' para stdout)")
    p.add_argument("--force", action="store_true", help="sobrescreve o arquivo se existir")
    p.add_argument("--no-color", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("wizard", parents=[common], help="assistente passo a passo que gera a configuração")
    p.add_argument("-o", "--output", default="oke-foundation.yaml", help="arquivo de configuração a gerar")
    p.set_defaults(func=cmd_wizard)

    p = sub.add_parser("versions", parents=[common], help="lista as versões do Kubernetes disponíveis na região")
    p.add_argument("--region", help="região (padrão: a do arquivo -c, do Cloud Shell ou do perfil do CLI)")
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("validate", parents=[common], help="valida a configuração (e, por padrão, contra a OCI)")
    p.add_argument("--offline", action="store_true", help="apenas validação estática, sem acessar a OCI")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("plan", parents=[common], help="mostra o que será criado, alterado ou removido")
    p.add_argument("--json", action="store_true", help="saída em JSON")
    p.add_argument("--detailed-exitcode", action="store_true", help="retorna 4 quando houver alterações")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply", parents=[common], help="aplica o plano (pede confirmação)")
    p.add_argument("--auto-approve", action="store_true", help="não pede confirmação")
    p.add_argument("--allow-delete", action="store_true",
                   help="com --auto-approve, permite que o plano remova recursos")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("destroy", parents=[common], help="remove somente os recursos criados por esta implantação")
    p.add_argument("--auto-approve", action="store_true", help="não pede confirmação")
    p.set_defaults(func=cmd_destroy)

    p = sub.add_parser("output", parents=[common], help="mostra os OCIDs gerenciados e o comando de kubeconfig")
    p.add_argument("--json", action="store_true", help="saída em JSON")
    p.set_defaults(func=cmd_output)
    return parser


def main(argv: Optional[List[str]] = None, gateway_factory: GatewayFactory = default_gateway) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "no_color", False):
        out.set_color(False)
    try:
        return args.func(args, gateway_factory)
    except SystemExit as exc:
        return int(exc.code or 0)
    except OkeFoundationError as exc:
        print(out.c("Erro: ", "red") + str(exc), file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("\nInterrompido.", file=sys.stderr)
        return EXIT_ABORTED
    except Exception as exc:  # noqa: BLE001
        status = getattr(exc, "status", None)
        message = getattr(exc, "message", None)
        if status is not None and message is not None:  # oci.exceptions.ServiceError
            print(out.c("Erro da OCI ", "red") + f"({status} {getattr(exc, 'code', '')}): {message}", file=sys.stderr)
            hint = oci_error_hint(getattr(exc, "code", ""), message)
            if hint:
                print(out.c("Como resolver: ", "yellow") + hint, file=sys.stderr)
            return EXIT_ERROR
        raise


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
