# Oracle OKE Foundation: arquitetura

> **Status:** Fases 1 e 2 implementadas: rede nos três modos e cluster com node pools, em Flannel e VCN-Native.
> Os testes rodam contra uma OCI simulada em memória. Ainda **não houve execução contra uma tenancy real** (seção 11).

## 1. Objetivo e escopo

CLI em Python, sobre o OCI SDK, para qualquer tenancy, compartment ou região, que:

1. **Prepara a fundação de rede do OKE.** Pode criar uma rede nova, complementar uma VCN existente ou reutilizar subnets prontas.
2. **Cria um cluster OKE (opcional)** com CNI `FLANNEL_OVERLAY` ou `OCI_VCN_IP_NATIVE` e node pools gerenciados.

Fora do escopo atual: virtual node pools, upgrade de versão do Kubernetes, add-ons, bastion e policies IAM.

Inspiração: [wuilber002/oci-oke-net-to-custom-cluster](https://github.com/wuilber002/oci-oke-net-to-custom-cluster). O código é novo, escrito a partir da documentação Oracle, sem reaproveitar trechos do original (seção 12).

## 2. Decisão de motor: Python + OCI SDK

Escolhido para priorizar uma CLI própria, sem dependência de Terraform. As garantias que o Terraform daria (estado, `plan`, idempotência, remoção ordenada) são implementadas pela própria ferramenta (seção 6).

## 3. Cenários

Dois eixos independentes: **`network.mode`** × **`cluster.enabled`**.

| `network.mode` | O que faz | Removido no `destroy` |
| --- | --- | --- |
| `create` | Cria VCN, IGW, NAT, SGW, route tables, security list vazia, NSGs e subnets | Tudo |
| `extend` | Usa uma VCN existente e reutiliza seus gateways. Cria subnets, route tables e NSGs (equivale ao script original). Com `create_missing_gateways: true`, cria os gateways ausentes | Só o que criou |
| `existing` | Usa subnets prontas e cria apenas os NSGs (desligável com `create_nsgs: false`) | Só os NSGs |

| Cenário | Exemplo |
| --- | --- |
| Somente rede | [`examples/01-rede-nova-somente.yaml`](../examples/01-rede-nova-somente.yaml) |
| Cluster Flannel em subnets existentes | [`examples/02-rede-existente-flannel.yaml`](../examples/02-rede-existente-flannel.yaml) |
| Completo, VCN-Native | [`examples/03-completo-vcn-native.yaml`](../examples/03-completo-vcn-native.yaml) |
| Complementar VCN existente | [`examples/04-vcn-existente-extend.yaml`](../examples/04-vcn-existente-extend.yaml) |

Para isolar o ciclo de vida da rede e do cluster em produção, use duas implantações (dois valores de `deployment`): uma só de rede (`cluster.enabled: false`) e outra com `mode: existing` apontando para as subnets da primeira. Assim, o `destroy` do cluster não alcança a rede.

## 4. Experiência de execução

```bash
pip install .                                  # ou: pip install -e '.[dev]'
oke-foundation init -o oke-foundation.yaml     # gera configuração de exemplo comentada
oke-foundation validate -c oke-foundation.yaml # estática + contra a OCI (--offline: só estática)
oke-foundation plan     -c oke-foundation.yaml # o que será criado/alterado/removido
oke-foundation apply    -c oke-foundation.yaml # mostra o plano e pede 'sim'
oke-foundation output   -c oke-foundation.yaml # OCIDs + comando de kubeconfig
oke-foundation destroy  -c oke-foundation.yaml # pede o nome da implantação
```

- **Autenticação** (`--auth`): `auto` (Cloud Shell quando detectado, senão API key), `api_key`, `security_token`, `instance_principal`, `resource_principal` ou `cloud_shell`. Também há `--profile` e `--oci-config`.
- **Automação:** `apply --auto-approve`, `plan --json` e `plan --detailed-exitcode` (código 4 quando há mudanças). Não há prompt interativo obrigatório, ao contrário do aviso de isenção do script original.
- **Códigos de saída:** 0 sucesso, 1 erro de execução/OCI, 2 configuração inválida, 3 cancelado, 4 plano com mudanças.

## 5. Estrutura do código

```
src/oke_foundation/
├── cli.py           # comandos, confirmação, registro local
├── config.py        # YAML estrito (rejeita chaves desconhecidas) + validação estática
├── netcalc.py       # sobreposição, contenção e capacidade de CIDRs
├── rules.py         # matriz de regras de NSG por CNI (funções puras)
├── discovery.py     # leitura da OCI + validações que dependem dela
├── desired.py       # configuração + descoberta -> lista de recursos desejados
├── planner.py       # diff desejado x existente -> plano ordenado
├── executor.py      # apply / destroy
├── gateway.py       # interface de acesso à nuvem
├── oci_gateway.py   # implementação com OCI SDK (waiters, work requests, paginação, retry)
├── auth.py          # métodos de autenticação
└── render.py        # saída em texto
tests/               # pytest; fake_gateway.py simula a OCI em memória
```

O fluxo é sempre **carregar → validar (estático) → descobrir → validar (online) → montar desejado → planejar → executar**. Todas as chamadas à OCI passam por `CloudGateway`, o que permite testar o fluxo inteiro sem credenciais.

## 6. Estado, idempotência e remoção

**A fonte da verdade são as tags na própria OCI, não um arquivo local.** Todo recurso criado recebe:

| Tag (freeform) | Valor |
| --- | --- |
| `okef-deployment` | nome da implantação (`deployment`) |
| `okef-key` | endereço lógico, ex.: `subnet.workers`, `nsg.api`, `node_pool.general` |

Consequências:

- **Reexecução:** a descoberta encontra os recursos pelas tags e o plano mostra `=` (sem alteração). Nada é duplicado.
- **Retomada após falha:** cada recurso é marcado ao ser criado. Se a execução parar no meio, o próximo `apply` reaproveita o que já existe e continua.
- **Correção de drift:** regras de NSG e rotas alteradas manualmente são detectadas e restauradas. O `size` dos node pools é reconciliado.
- **Remoção de órfãos:** um recurso gerenciado que deixa de ser necessário é removido no `apply`. Exemplos: o NAT quando `workers_internet_egress: false`, ou um node pool retirado da configuração.
- **Mudanças bloqueadas:** CIDR de subnet e **CNI do cluster** (imutável no OKE). O plano falha com uma explicação, em vez de recriar o recurso.
- **`destroy`:** remove apenas recursos com a tag da implantação, na ordem inversa de dependência (node pools → cluster → subnets → NSGs → route tables → gateways → VCN). Antes, esvazia as regras dos NSGs, porque um NSG referenciado por outro não pode ser removido. Recursos descobertos (VCN, gateways e subnets pré-existentes) nunca entram na lista.
- **Registro local:** `.oke-foundation/<deployment>.json` guarda os OCIDs após o `apply`, apenas para consulta.

> Não altere `deployment` depois de criar: a ferramenta deixaria de reconhecer os recursos.
> Não remova as tags `okef-*` manualmente.

## 7. Topologia de rede

### 7.1 Subnets (todas regionais)

| Papel | Flannel | VCN-Native | Default | Padrão |
| --- | --- | --- | --- | --- |
| `api` | sim | sim | privada | /28 |
| `workers` | sim | sim | privada | /20 |
| `pods` | não | sim | privada | /18 |
| `lb` | sim | sim | pública | /24 |

Se `network.subnets` for omitido e a VCN for /16, esse layout é aplicado automaticamente. O DNS label padrão é `oke<papel>`, e o modo `extend` verifica conflito com as subnets existentes.

### 7.2 Route tables

| Route table | Destino | Alvo |
| --- | --- | --- |
| `rt-public` | `0.0.0.0/0` | Internet Gateway |
| `rt-private` | `0.0.0.0/0` | NAT Gateway (omitida se `workers_internet_egress: false`) |
| `rt-private` | `All <região> Services in Oracle Services Network` | Service Gateway |

As subnets criadas recebem uma **security list vazia** (`sl-empty`) para não herdar a lista padrão da VCN, que libera SSH de `0.0.0.0/0`. Todo o controle de tráfego fica nos NSGs.

### 7.3 Planejamento de IPs (validado antes de criar)

- Subnets contidas nos CIDRs da VCN e sem sobreposição entre si, nem com subnets existentes (modo `extend`).
- `services_cidr` (e `pods_cidr`, no Flannel) sem sobreposição com a VCN.
- `workers`: IPs utilizáveis (total − 3 reservados pela OCI) ≥ soma dos `size`.
- `pods` (VCN-Native): IPs utilizáveis ≥ Σ(`size` × `max_pods_per_node`). Com folga menor que 20%, a ferramenta emite um aviso.

## 8. Segurança (NSGs)

Regras definidas em [`rules.py`](../src/oke_foundation/rules.py), entre NSGs e não entre CIDRs, conforme [Network Resource Configuration for Cluster Creation](https://docs.oracle.com/en-us/iaas/Content/ContEng/Concepts/contengnetworkconfig.htm). Para listar todas as regras: `oke-foundation plan -v`.

| NSG | Entrada | Saída |
| --- | --- | --- |
| `api` | workers: TCP 6443, 12250, ICMP 3/4 · pods (Native): TCP 6443, 12250 · `api_allowed_cidrs`: TCP 6443 | OSN: TCP 443 · workers: TCP, ICMP 3/4 · pods (Native): all |
| `workers` | workers: all · api: TCP · lb: TCP 30000-32767, 10256 · `0.0.0.0/0`: ICMP 3/4 · pods (Native): all · `worker_ssh_allowed_cidrs`: TCP 22 | workers: all · api: TCP 6443, 12250, ICMP 3/4 · OSN: TCP · pods (Native): all · internet (opcional) |
| `pods` (Native) | workers, pods, api: all | pods, workers: all · api: TCP 6443, 12250, ICMP 3/4 · OSN: TCP · internet (opcional) |
| `lb` | `lb_allowed_cidrs` × `lb_allowed_ports` | workers: TCP 30000-32767, 10256 |

Os NSGs são associados ao endpoint da API (`api`), aos nodes (`workers`) e aos pods (`pods`). O NSG `lb` é aplicado por Service com a anotação `oci.oraclecloud.com/oci-network-security-groups` (o comando `output` mostra o valor).

Defaults restritivos, em relação ao script original:

| Item | Original | Agora |
| --- | --- | --- |
| SSH nos workers | `0.0.0.0/0:22` | Sem regra. `0.0.0.0/0` é recusado |
| API 6443 | `0.0.0.0/0` | Só a VCN. `0.0.0.0/0` exige `allow_public_api_from_anywhere: true` |
| Security list padrão da VCN | Herdada | Substituída por lista vazia |

## 9. Validações

| Nível | Exemplos |
| --- | --- |
| Estática (`validate --offline`) | chaves desconhecidas no YAML, formato de OCIDs e CIDRs, compartment raiz, subnets obrigatórias por CNI, sobreposições, capacidade, shapes Flex sem OCPU/memória, endpoint público em subnet privada |
| Online (`validate`, `plan`, `apply`) | VCN e gateways existentes, SGW com *All Services*, sobreposição e DNS label com subnets existentes, subnets de VCNs diferentes, subnets específicas de AD, versão do Kubernetes disponível, imagem compatível com versão e arquitetura do shape (x86, ARM, GPU), ADs, recursos gerenciados duplicados, troca de CNI |

## 10. Testes

```bash
pip install -e '.[dev]'
pytest
```

- `test_config.py` / `test_rules.py`: validação estática, matriz de regras e seleção de imagem.
- `test_lifecycle.py`: fluxos completos pela CLI contra a OCI simulada, incluindo criação nos três modos, idempotência, retomada após falha, correção de drift, resize, troca de CNI bloqueada, remoção de órfãos e `destroy` sem tocar recursos pré-existentes. A simulação recusa operações fora de ordem, como OCI: remover VCN com dependentes ou NSG referenciado por outro.
- `test_oci_gateway.py`: montagem dos modelos do SDK (cluster e node pool por CNI, subnets, ida e volta das regras de NSG, lotes de 25 regras), com os clientes OCI substituídos por mocks.

## 11. Pendências antes de produção

1. **Execução contra uma tenancy de teste** nos 4 exemplos, incluindo `destroy`. Os pontos com maior risco de divergência em relação à API real:
   - nomes das imagens OKE usados na seleção automática;
   - estados de ciclo de vida usados pelos waiters;
   - `entity_type` retornado nos work requests de cluster e node pool.
2. Conferir as regras de NSG novamente contra a documentação Oracle vigente.
3. Policies IAM mínimas por cenário, documentadas no README (rede e cluster em compartments diferentes).

## 12. Licenciamento

O código é original e não copia o script de referência (GPL-3.0), portanto não herda essa licença. **Falta escolher a licença do repositório.** Sugestão: Apache-2.0 ou UPL-1.0.

## 13. Roadmap

| Fase | Entrega |
| --- | --- |
| 1-2 ✅ | Rede (`create`/`extend`/`existing`), NSGs por CNI, cluster e node pools, plan/apply/destroy |
| 3 | Validação em tenancy real, virtual node pools (VCN-Native + `ENHANCED_CLUSTER`), policies IAM opcionais |
| 4 | Add-ons do cluster, bastion opcional, upgrade de versão |
