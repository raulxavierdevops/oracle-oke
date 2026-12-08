"""OCI authentication: API key, session token, instance/resource principal, Cloud Shell."""
from __future__ import annotations

import os
from typing import Optional, Tuple

from .model import OkeFoundationError

METHODS = ("auto", "api_key", "security_token", "instance_principal", "resource_principal", "cloud_shell")
CLOUD_SHELL_TOKEN = "/etc/oci/delegation_token"

# Values of OCI_CLI_AUTH (as used by the OCI CLI) -> method of this tool
_CLI_AUTH = {
    "api_key": "api_key",
    "security_token": "security_token",
    "instance_principal": "instance_principal",
    "resource_principal": "resource_principal",
    "instance_obo_user": "cloud_shell",
}

DESCRIPTION = {
    "cloud_shell": "Cloud Shell (sessão do usuário logado no Console; nenhuma chave necessária)",
    "instance_principal": "instance principal (permissões do dynamic group da instância)",
    "resource_principal": "resource principal (permissões do recurso OCI)",
    "security_token": "session token do OCI CLI (oci session authenticate)",
    "api_key": "API key do perfil do OCI CLI (~/.oci/config)",
}


def default_config_file() -> str:
    return os.environ.get("OCI_CLI_CONFIG_FILE") or os.environ.get("OCI_CONFIG_FILE") or "~/.oci/config"


def detect_method() -> str:
    """Pick the authentication already available in the environment."""
    cli_auth = os.environ.get("OCI_CLI_AUTH", "").lower()
    if os.environ.get("OCI_CLI_CLOUD_SHELL", "").lower() == "true" or cli_auth == "instance_obo_user":
        return "cloud_shell"
    if cli_auth in _CLI_AUTH:
        return _CLI_AUTH[cli_auth]
    return "api_key"


def default_region(method: str, config_file: str, profile: str) -> Optional[str]:
    """Region of the current environment (Cloud Shell/CLI variables or CLI profile)."""
    for var in ("OCI_REGION", "OCI_CLI_REGION"):
        if os.environ.get(var):
            return os.environ[var]
    if method in ("api_key", "security_token", "cloud_shell"):
        try:
            import oci

            return oci.config.from_file(os.path.expanduser(config_file), profile).get("region")
        except Exception:  # noqa: BLE001 - no profile: the caller asks for the region
            return None
    return None


def cloud_shell_tenancy(file_tenancy: Optional[str] = None) -> Optional[str]:
    """Tenancy of the user logged in to Cloud Shell."""
    for value in (os.environ.get("OCI_TENANCY"), os.environ.get("OCI_CLI_TENANCY"), file_tenancy):
        if value and value.startswith("ocid1.tenancy."):
            return value
    return None


def build(method: str, region: str, config_file: str, profile: str) -> Tuple[dict, Optional[object], Optional[str]]:
    """Return (oci_config, signer, tenancy_id)."""
    import oci  # imported lazily so `validate --offline` works without credentials

    if method == "auto":
        method = detect_method()

    try:
        if method == "api_key":
            cfg = oci.config.from_file(os.path.expanduser(config_file), profile)
            cfg["region"] = region
            oci.config.validate_config(cfg)
            return cfg, None, cfg["tenancy"]

        if method == "security_token":
            cfg = oci.config.from_file(os.path.expanduser(config_file), profile)
            cfg["region"] = region
            with open(os.path.expanduser(cfg["security_token_file"]), encoding="utf-8") as fh:
                token = fh.read().strip()
            key = oci.signer.load_private_key_from_file(cfg["key_file"])
            signer = oci.auth.signers.SecurityTokenSigner(token, key)
            return cfg, signer, cfg.get("tenancy")

        if method == "instance_principal":
            signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
            return {"region": region}, signer, signer.tenancy_id

        if method == "resource_principal":
            signer = oci.auth.signers.get_resource_principals_signer()
            return {"region": region}, signer, signer.tenancy_id

        if method == "cloud_shell":
            token_file = CLOUD_SHELL_TOKEN
            file_tenancy = None
            try:
                cfg = oci.config.from_file(os.path.expanduser(config_file), profile)
                token_file = cfg.get("delegation_token_file", token_file)
                file_tenancy = cfg.get("tenancy")
            except Exception:  # noqa: BLE001 - Cloud Shell config is optional
                pass
            with open(os.path.expanduser(token_file), encoding="utf-8") as fh:
                token = fh.read().strip()
            signer = oci.auth.signers.InstancePrincipalsDelegationTokenSigner(delegation_token=token)
            # The signer's own tenancy is the Cloud Shell service's, not the user's:
            # take the user's tenancy from the environment/config, as the OCI CLI does.
            tenancy = cloud_shell_tenancy(file_tenancy) or signer.tenancy_id
            return {"region": region, "tenancy": tenancy}, signer, tenancy
    except OkeFoundationError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface any SDK auth error as a clean message
        raise OkeFoundationError(f"Falha na autenticação OCI ({method}): {exc}") from None

    raise OkeFoundationError(f"Método de autenticação desconhecido: {method}")
