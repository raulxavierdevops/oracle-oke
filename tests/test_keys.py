"""SSH keys per deployment in ~/.oke-foundation/auth/<deployment>/."""
import os
import shutil
import stat

import pytest

from oke_foundation import config as C
from oke_foundation import keys

needs_keygen = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen não instalado")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


@needs_keygen
def test_generate_creates_private_folder_and_keys(home):
    assert keys.generate("dev") is None
    folder = home / ".oke-foundation" / "auth" / "dev"
    for path, mode in ((home / ".oke-foundation", 0o700), (home / ".oke-foundation" / "auth", 0o700),
                       (folder, 0o700), (folder / "id_rsa", 0o600), (folder / "id_rsa.pub", 0o644)):
        assert stat.S_IMODE(os.stat(path).st_mode) == mode, path
    key, error = keys.read_public_key("~/.oke-foundation/auth/dev/id_rsa.pub")
    assert error is None and key.startswith("ssh-rsa ") and key.endswith("oke-foundation-dev")
    assert keys.generate("dev") == "~/.oke-foundation/auth/dev/id_rsa já existe", "nunca sobrescreve uma chave"


def test_generate_without_ssh_keygen(home, monkeypatch):
    monkeypatch.setattr(keys.shutil, "which", lambda _: None)
    assert keys.generate("dev") == "ssh-keygen não está instalado"


def test_read_public_key_rejects_private_key_and_missing_file(home):
    (home / "k").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
    assert "PRIVADA" in keys.read_public_key("~/k")[1]
    assert "não encontrado" in keys.read_public_key("~/nada.pub")[1]


def _cfg(pool_extra):
    from conftest import BASE

    data = dict(BASE, node_pools={"np1": dict(BASE["node_pools"]["general"], **pool_extra)})
    data["access"] = {"worker_ssh_allowed_cidrs": ["10.0.0.0/16"]}
    return C.from_dict(data)


def test_config_reads_public_key_file(home):
    (home / "id.pub").write_text("ssh-ed25519 AAAAteste x\n")
    cfg = _cfg({"ssh_public_key_file": "~/id.pub"})
    assert cfg.node_pools["np1"].ssh_public_key == "ssh-ed25519 AAAAteste x"
    assert C.validate_static(cfg).errors == []

    cfg = _cfg({"ssh_public_key_file": "~/faltando.pub"})
    assert any("ssh_public_key_file: arquivo não encontrado" in e for e in C.validate_static(cfg).errors)

    cfg = _cfg({"ssh_public_key_file": "~/id.pub", "ssh_public_key": "ssh-rsa AAAAoutra"})
    assert any("não os dois" in e for e in C.validate_static(cfg).errors)


def test_output_shows_ssh_command(home, run, base, gw):
    folder = home / ".oke-foundation" / "auth" / "test-oke"
    folder.mkdir(parents=True)
    (folder / "id_rsa").write_text("privada")
    (folder / "id_rsa.pub").write_text("ssh-rsa AAAAteste x\n")
    base["access"] = {"worker_ssh_allowed_cidrs": ["10.0.0.0/16"]}
    base["node_pools"]["general"]["ssh_public_key_file"] = "~/.oke-foundation/auth/test-oke/id_rsa.pub"
    code, out, err = run(base, gw, "apply", "--auto-approve")
    assert code == 0, err
    assert gw.by_key("node_pool.general")["attrs"]["ssh_public_key"] == "ssh-rsa AAAAteste x"
    assert "ssh -i ~/.oke-foundation/auth/test-oke/id_rsa opc@<IP privado do node>" in out

    code, out, _ = run(base, gw, "destroy", "--auto-approve")
    assert code == 0 and "rm -r ~/.oke-foundation/auth/test-oke" in out
    assert (folder / "id_rsa").exists(), "o destroy não apaga a chave"
