"""SSH keys of a deployment, kept outside any repository.

Layout (folder 700, private key 600):

    ~/.oke-foundation/auth/<deployment>/id_rsa       private key: stays here, never sent anywhere
    ~/.oke-foundation/auth/<deployment>/id_rsa.pub   public key: placed on the nodes by the node pool

Only the public key goes to the OCI. SSH is optional: without it nothing here is created.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional, Tuple

AUTH_ROOT = "~/.oke-foundation/auth"
KEY_NAME = "id_rsa"
NODE_USER = "opc"  # default user of the Oracle Linux images used by OKE


def auth_dir(deployment: str) -> str:
    """Display form (with ~) of the deployment's key folder."""
    return f"{AUTH_ROOT}/{deployment}"


def key_paths(deployment: str) -> Tuple[str, str]:
    """(private, public) paths, display form (with ~)."""
    private = f"{auth_dir(deployment)}/{KEY_NAME}"
    return private, private + ".pub"


def private_key_for(public_path: str) -> Optional[str]:
    """Private key next to a public key file, if it exists (for the ssh command shown by output)."""
    if not public_path.endswith(".pub"):
        return None
    private = public_path[: -len(".pub")]
    return private if os.path.isfile(os.path.expanduser(private)) else None


def _make_private_dirs(path: str) -> None:
    """Create the folder and its parents with mode 700 (also tightening an existing one)."""
    root = os.path.expanduser("~/.oke-foundation")
    os.makedirs(path, mode=0o700, exist_ok=True)
    current = path
    while True:
        os.chmod(current, 0o700)
        if os.path.normpath(current) == os.path.normpath(root) or os.path.dirname(current) == current:
            break
        current = os.path.dirname(current)
        if not current.startswith(root):
            break


def generate(deployment: str) -> Optional[str]:
    """Generate the deployment's key pair (RSA 4096, no passphrase). Returns an error message or None."""
    private, _ = key_paths(deployment)
    full = os.path.expanduser(private)
    if os.path.exists(full):
        return f"{private} já existe"
    if not shutil.which("ssh-keygen"):
        return "ssh-keygen não está instalado"
    _make_private_dirs(os.path.dirname(full))
    result = subprocess.run(
        ["ssh-keygen", "-q", "-t", "rsa", "-b", "4096", "-N", "", "-C", f"oke-foundation-{deployment}", "-f", full],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return result.stderr.strip() or "ssh-keygen falhou"
    os.chmod(full, 0o600)
    os.chmod(full + ".pub", 0o644)
    return None


def read_public_key(path: str) -> Tuple[Optional[str], Optional[str]]:
    """(key, error) for a public key file."""
    full = os.path.expanduser(path)
    if not os.path.isfile(full):
        return None, f"arquivo não encontrado: {path}"
    with open(full, encoding="utf-8") as fh:
        key = fh.read().strip()
    if "PRIVATE KEY" in key:
        return None, f"{path} é uma chave PRIVADA; informe o arquivo .pub"
    if not key.startswith(("ssh-", "ecdsa-")):
        return None, f"{path} não parece uma chave pública OpenSSH (ssh-rsa/ssh-ed25519 ...)"
    return key, None
