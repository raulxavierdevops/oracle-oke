# oracle-oke

CLI em Python para criar a **fundação de rede do OKE** (Oracle Container Engine for Kubernetes) e, opcionalmente, o **cluster**, com escolha explícita do CNI: **Flannel** (`FLANNEL_OVERLAY`) ou **OCI VCN-Native** (`OCI_VCN_IP_NATIVE`).

- **Sem credenciais:** usa a sessão já autenticada do **Cloud Shell** ou de um OCI CLI configurado.
- **Assistente passo a passo** (`oke-foundation wizard`): lista compartments, VCNs, subnets e **versões do Kubernetes**, sugere nomes e blocos CIDR, e em cada etapa você aceita o recomendado, escolhe um recurso existente ou define o seu.
- **Fundação flexível:** criar tudo, complementar uma VCN existente ou reaproveitar subnets prontas, papel por papel.
- **Público ou privado** por subnet e para o endpoint da API.
- **Segurança:** NSGs (padrão), Security Lists **stateful** ou **stateless**, ou ambos. Defaults restritivos: sem SSH, API fechada para a internet e sem a security list padrão da VCN.
- `plan` antes de qualquer mudança. Reexecução **idempotente**, retomada após falha e correção de drift. O `destroy` remove **somente** o que a ferramenta criou.

> **Aviso.** Ferramenta não oficial, sem suporte da Oracle. Teste em ambiente de homologação antes de usar em produção.
> Ainda não foi executada contra uma tenancy real (veja [pendências](docs/ARQUITETURA.md#11-pendências-antes-de-produção)).

## Início rápido (Cloud Shell)

Guia completo, com permissões IAM e acesso ao cluster: **[docs/PASSO-A-PASSO.md](docs/PASSO-A-PASSO.md)**. Antes de começar, confira os [pré-requisitos](docs/PASSO-A-PASSO.md#1-pré-requisitos): permissões, limites da conta (contas Free Tier costumam ter limite zero de NAT Gateway) e, se quiser SSH nos nodes, uma chave no Cloud Shell.

Instalar:

```bash
git clone https://github.com/raulxavierdevops/oracle-oke.git
python3 -m venv ~/okef && source ~/okef/bin/activate && pip install ./oracle-oke
```

Em cada sessão nova do Cloud Shell, reative o ambiente com `source ~/okef/bin/activate` (o prompt mostra `(okef)`).

Responder as perguntas (Enter aceita o recomendado):

```bash
oke-foundation wizard
```

Revisar o plano e criar (pede `sim`):

```bash
oke-foundation apply -c oke-foundation.yaml
```

## Comandos

| Comando | Função |
| --- | --- |
| `wizard` | assistente que gera `oke-foundation.yaml` e, se você quiser, já mostra o plano e aplica |
| `versions` | versões do Kubernetes disponíveis na região |
| `init` | arquivo de referência com todas as opções comentadas |
| `validate [--offline]` | valida a configuração (estática e contra a OCI) |
| `plan [-v] [--json] [--detailed-exitcode]` | o que será criado, alterado ou removido (`-v` lista as regras de NSG) |
| `apply [--auto-approve] [--allow-delete]` | aplica o plano; remoções exigem digitar o nome da implantação ou `--allow-delete` |
| `output [--json]` | OCIDs gerenciados e comando `oci ce cluster create-kubeconfig` |
| `destroy [--auto-approve]` | remove os recursos da implantação |

A autenticação é detectada automaticamente (Cloud Shell, `OCI_CLI_AUTH` ou perfil do `~/.oci/config`). Para forçar: `--auth cloud_shell|instance_principal|resource_principal|security_token|api_key` e `--profile`.

## Exemplos de configuração

| Cenário | Arquivo |
| --- | --- |
| Somente rede (pronta para VCN-Native) | [`examples/01-rede-nova-somente.yaml`](examples/01-rede-nova-somente.yaml) |
| Cluster Flannel em subnets existentes | [`examples/02-rede-existente-flannel.yaml`](examples/02-rede-existente-flannel.yaml) |
| Rede + cluster VCN-Native, node pools x86 e ARM | [`examples/03-completo-vcn-native.yaml`](examples/03-completo-vcn-native.yaml) |
| Complementar uma VCN existente | [`examples/04-vcn-existente-extend.yaml`](examples/04-vcn-existente-extend.yaml) |
| VCN existente, reaproveitando a subnet de LB, com Security Lists stateful | [`examples/05-reaproveitar-subnet-security-lists.yaml`](examples/05-reaproveitar-subnet-security-lists.yaml) |

## Flannel ou VCN-Native?

| | Flannel | VCN-Native |
| --- | --- | --- |
| IP dos pods | rede overlay (`pods_cidr`) | IP da VCN (subnet `pods`) |
| Subnet e NSG de pods | não | sim |
| Virtual nodes | não | sim (fase 3) |
| Planejamento de IP | `pods_cidr` sem sobreposição com a VCN | subnet `pods` ≥ nodes × `max_pods_per_node` |

**O CNI não pode ser trocado depois que o cluster é criado.** A ferramenta bloqueia essa mudança no `plan`.

## Documentação

- [Passo a passo no Cloud Shell](docs/PASSO-A-PASSO.md)
- [Arquitetura, modelo de estado, regras de NSG/Security Lists e validações](docs/ARQUITETURA.md)

## Desenvolvimento

```bash
pip install -e '.[dev]'
pytest
```

Os testes não acessam a OCI: o fluxo completo roda contra uma OCI simulada em memória (`tests/fake_gateway.py`).

## Créditos

Inspirado em [wuilber002/oci-oke-net-to-custom-cluster](https://github.com/wuilber002/oci-oke-net-to-custom-cluster). Este projeto é uma reimplementação independente, sem reaproveitamento de código.
