"""OCI authentication: API key, session token, instance/resource principal, Cloud Shell."""
from __future__ import annotations

import os
from typing import Optional, Tuple

from .model import OkeFoundationError

METHODS = ("auto", "api_key", "security_token", "instance_principal", "resource_principal", "cloud_shell")
CLOUD_SHELL_TOKEN = "/etc/oci/delegation_token"


def build(method: str, region: str, config_file: str, profile: str) -> Tuple[dict, Optional[object], Optional[str]]:
    """Return (oci_config, signer, tenancy_id)."""
    import oci  # imported lazily so `validate --offline` works without credentials

    if method == "auto":
        method = "cloud_shell" if os.environ.get("OCI_CLI_CLOUD_SHELL", "").lower() == "true" else "api_key"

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
            try:
                cfg = oci.config.from_file(os.path.expanduser(config_file), profile)
                token_file = cfg.get("delegation_token_file", token_file)
            except Exception:  # noqa: BLE001 - Cloud Shell config is optional
                pass
            with open(os.path.expanduser(token_file), encoding="utf-8") as fh:
                token = fh.read().strip()
            signer = oci.auth.signers.InstancePrincipalsDelegationTokenSigner(delegation_token=token)
            return {"region": region, "tenancy": signer.tenancy_id}, signer, signer.tenancy_id
    except OkeFoundationError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface any SDK auth error as a clean message
        raise OkeFoundationError(f"Falha na autenticação OCI ({method}): {exc}") from None

    raise OkeFoundationError(f"Método de autenticação desconhecido: {method}")
