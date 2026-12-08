# oracle-oke

CLI em Python para criar a **fundação de rede do OKE** (Oracle Container Engine for Kubernetes) e, opcionalmente, o **cluster**, com escolha explícita do CNI: **Flannel** (`FLANNEL_OVERLAY`) ou **OCI VCN-Native** (`OCI_VCN_IP_NATIVE`).

- Três modos de rede: criar tudo, **complementar uma VCN existente** ou **reutilizar subnets prontas**.
- `plan` antes de qualquer mudança. Reexecução **idempotente**, retomada após falha e correção de drift.
- `destroy` remove **somente** o que a ferramenta criou (identificado por tags).
- Segurança por NSGs, restritiva por padrão: sem SSH, API fechada para a internet e sem a security list padrão da VCN.

> **Aviso.** Ferramenta não oficial, sem suporte da Oracle. Teste em ambiente de homologação antes de usar em produção.
> Ainda não foi executada contra uma tenancy real (veja [pendências](docs/ARQUITETURA.md#11-pendências-antes-de-produção)).

## Instalação

Requer Python 3.9+. Funciona no OCI Cloud Shell.

```bash
git clone https://github.com/raulxavierdevops/oracle-oke.git
cd oracle-oke
pip install .
```

## Uso

```bash
oke-foundation init -o oke-foundation.yaml   # configuração de exemplo comentada
# edite: deployment, region, compartment_ocid, cni, network.mode...
oke-foundation plan  -c oke-foundation.yaml
oke-foundation apply -c oke-foundation.yaml
```

Exemplo de plano:

```
Plano da implantação 'prd-oke'  (região sa-saopaulo-1, CNI OCI_VCN_IP_NATIVE, rede 'create', cluster sim)

  + vcn.main               prd-oke-vcn                        10.0.0.0/16
  + nat_gateway.nat        prd-oke-nat
  + nsg.workers            prd-oke-nsg-workers                13 regra(s)
  + subnet.pods            prd-oke-sn-pods                    10.0.64.0/18 (privada)
  + cluster.main           prd-oke                            ENHANCED_CLUSTER, OCI_VCN_IP_NATIVE, v1.34.1, endpoint público
  + node_pool.general      prd-oke-general                    3 x VM.Standard.E5.Flex (4 OCPU, 32 GB) em 3 AD(s)
  ...
Resumo: 18 a criar, 0 a alterar, 0 a remover, 0 sem alteração, 0 existente(s) apenas referenciado(s).
```

| Comando | Função |
| --- | --- |
| `init` | gera `oke-foundation.yaml` de exemplo |
| `validate [--offline]` | valida a configuração (estática e contra a OCI) |
| `plan [-v] [--json] [--detailed-exitcode]` | mostra o que será criado, alterado ou removido (`-v` lista as regras de NSG) |
| `apply [--auto-approve]` | aplica o plano |
| `output [--json]` | OCIDs gerenciados e comando `oci ce cluster create-kubeconfig` |
| `destroy [--auto-approve]` | remove os recursos da implantação |

Autenticação: `--auth auto|api_key|security_token|instance_principal|resource_principal|cloud_shell`, além de `--profile` e `--oci-config`.

## Exemplos

| Cenário | Arquivo |
| --- | --- |
| Somente rede (pronta para VCN-Native) | [`examples/01-rede-nova-somente.yaml`](examples/01-rede-nova-somente.yaml) |
| Cluster Flannel em subnets existentes | [`examples/02-rede-existente-flannel.yaml`](examples/02-rede-existente-flannel.yaml) |
| Rede + cluster VCN-Native, node pools x86 e ARM | [`examples/03-completo-vcn-native.yaml`](examples/03-completo-vcn-native.yaml) |
| Complementar uma VCN existente | [`examples/04-vcn-existente-extend.yaml`](examples/04-vcn-existente-extend.yaml) |

## Flannel ou VCN-Native?

| | Flannel | VCN-Native |
| --- | --- | --- |
| IP dos pods | rede overlay (`pods_cidr`) | IP da VCN (subnet `pods`) |
| Subnet e NSG de pods | não | sim |
| Virtual nodes | não | sim (fase 3) |
| Planejamento de IP | `pods_cidr` sem sobreposição com a VCN | subnet `pods` ≥ nodes × `max_pods_per_node` |

**O CNI não pode ser trocado depois que o cluster é criado.** A ferramenta bloqueia essa mudança no `plan`.

## Documentação

- [Arquitetura, modelo de estado, regras de NSG e validações](docs/ARQUITETURA.md)

## Desenvolvimento

```bash
pip install -e '.[dev]'
pytest
```

Os testes não acessam a OCI: o fluxo completo roda contra uma OCI simulada em memória (`tests/fake_gateway.py`).

## Créditos

Inspirado em [wuilber002/oci-oke-net-to-custom-cluster](https://github.com/wuilber002/oci-oke-net-to-custom-cluster). Este projeto é uma reimplementação independente, sem reaproveitamento de código.
