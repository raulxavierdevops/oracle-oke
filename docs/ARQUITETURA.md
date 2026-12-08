# Oracle OKE Foundation: arquitetura

> **Status:** rede (criar, complementar ou reaproveitar por papel), NSGs e Security Lists (stateful/stateless), cluster e node pools em Flannel e VCN-Native, além do assistente interativo.
> Guia de uso: [PASSO-A-PASSO.md](PASSO-A-PASSO.md).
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
| `extend` | Usa uma VCN existente e reutiliza seus gateways. Cria as subnets, route tables e NSGs necessários (equivale ao script original). Papéis listados em `existing_subnets` reaproveitam subnets da VCN; os demais são criados. Com `create_missing_gateways: true`, cria os gateways ausentes | Só o que criou |
| `existing` | Usa somente subnets prontas (todos os papéis) e cria os NSGs (desligável com `security.nsgs: false`) | Só os NSGs |

| Cenário | Exemplo |
| --- | --- |
| Somente rede | [`examples/01-rede-nova-somente.yaml`](../examples/01-rede-nova-somente.yaml) |
| Cluster Flannel em subnets existentes | [`examples/02-rede-existente-flannel.yaml`](../examples/02-rede-existente-flannel.yaml) |
| Completo, VCN-Native | [`examples/03-completo-vcn-native.yaml`](../examples/03-completo-vcn-native.yaml) |
| Complementar VCN existente | [`examples/04-vcn-existente-extend.yaml`](../examples/04-vcn-existente-extend.yaml) |
| VCN existente, reaproveitando uma subnet, com Security Lists | [`examples/05-reaproveitar-subnet-security-lists.yaml`](../examples/05-reaproveitar-subnet-security-lists.yaml) |

Para isolar o ciclo de vida da rede e do cluster em produção, use duas implantações (dois valores de `deployment`): uma só de rede (`cluster.enabled: false`) e outra com `mode: existing` apontando para as subnets da primeira. Assim, o `destroy` do cluster não alcança a rede.

## 4. Experiência de execução

```bash
pip install .                                  # ou: pip install -e '.[dev]'
oke-foundation wizard                          # assistente: gera oke-foundation.yaml (e opcionalmente aplica)
oke-foundation versions                        # versões do Kubernetes disponíveis na região
oke-foundation init -o oke-foundation.yaml     # referência com todas as opções comentadas
oke-foundation validate -c oke-foundation.yaml # estática + contra a OCI (--offline: só estática)
oke-foundation plan     -c oke-foundation.yaml # o que será criado/alterado/removido
oke-foundation apply    -c oke-foundation.yaml # mostra o plano e pede 'sim'
oke-foundation output   -c oke-foundation.yaml # OCIDs + comando de kubeconfig
oke-foundation destroy  -c oke-foundation.yaml # pede o nome da implantação
```

- **Autenticação sem credenciais próprias:** `--auth auto` (padrão) usa a sessão do ambiente. O Cloud Shell é reconhecido por `OCI_CLI_CLOUD_SHELL` ou `OCI_CLI_AUTH=instance_obo_user`; instance principal, resource principal e session token, por `OCI_CLI_AUTH`; nos demais casos, o perfil do `~/.oci/config`. A região padrão vem de `OCI_REGION`/`OCI_CLI_REGION` ou do perfil. O arquivo de configuração nunca contém credenciais.
- **Assistente (`wizard`):** 9 passos (ambiente, nome, compartment, CNI, rede, segurança, acesso, cluster, node pool). Cada passo tem um padrão recomendado (Enter), a escolha de um recurso existente pela lista (filtrável por texto, ou colando o OCID) e a opção de definir o próprio valor, com validação imediata. Ele lista as versões do Kubernetes da região e sugere blocos CIDR livres (`netcalc.suggest_layout`): o layout legível /28, /24, /20, /18 numa /16, reduzido proporcionalmente em VCNs pequenas ou ocupadas. Ao final, grava o YAML e oferece plan e apply.
- **Automação:** `apply --auto-approve`, `plan --json` e `plan --detailed-exitcode` (código 4 quando há mudanças). Não há prompt interativo obrigatório, ao contrário do aviso de isenção do script original.
- **Códigos de saída:** 0 sucesso, 1 erro de execução/OCI, 2 configuração inválida, 3 cancelado, 4 plano com mudanças.

## 5. Estrutura do código

```
src/oke_foundation/
├── cli.py           # comandos, confirmação, registro local
├── wizard.py        # assistente interativo (gera o YAML)
├── config.py        # YAML estrito (rejeita chaves desconhecidas) + validação estática
├── netcalc.py       # sobreposição, contenção e capacidade de CIDRs
├── rules.py         # matriz de regras de NSG por CNI (funções puras)
├── seclists.py      # Security Lists derivadas da mesma matriz (stateful/stateless)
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
| `okef-instance` | identificador aleatório da configuração (`instance_id`, 8 caracteres), gerado pelo `wizard` e pelo `init` |
| `okef-key` | endereço lógico, ex.: `subnet.workers`, `nsg.api`, `node_pool.general` |

O `instance_id` evita colisão de nomes: se outra pessoa usar o mesmo `deployment` no mesmo compartment, os recursos dela têm outro `okef-instance`. O `plan` e o `apply` param com erro (indicando o `instance_id` dono dos recursos), e o `destroy` ignora esses recursos com um aviso. Para assumir uma implantação existente, use o `instance_id` original no arquivo.

Consequências:

- **Reexecução:** a descoberta encontra os recursos pelas tags e o plano mostra `=` (sem alteração). Nada é duplicado.
- **Retomada após falha:** cada recurso é marcado ao ser criado. Se a execução parar no meio, o próximo `apply` reaproveita o que já existe e continua.
- **Correção de drift:** regras de NSG e rotas alteradas manualmente são detectadas e restauradas. O `size` e o nome (`name`) dos node pools são reconciliados sem recriar o pool.
- **Mudanças em node pools:** `shape`, `ocpus`/`memory_gbs`, `image_ocid`, `boot_volume_gbs`, `labels`, `availability_domains` e `ssh_public_key` são aplicados no mesmo pool com *node cycling* (`maximum_surge=1`, `maximum_unavailable=0`): um node novo entra antes de cada node antigo sair. A imagem em uso só muda quando `image_ocid` é definido ou quando o shape muda (por exemplo, x86 → ARM exige outra imagem). `size` e `name` sozinhos não substituem nodes. `max_pods_per_node` não é alterável no OKE: o plano falha e sugere criar outro node pool.
- **Remoção de órfãos:** um recurso gerenciado que deixa de ser necessário é removido no `apply`. Exemplos: o NAT quando `workers_internet_egress: false`, ou um node pool retirado da configuração. Quando o plano remove algo, o `apply` lista as remoções em vermelho e pede o nome da implantação, em vez de `sim`. Com `--auto-approve`, a execução é recusada (código 2) sem `--allow-delete`.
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

As subnets criadas nunca herdam a Security List padrão da VCN, que libera SSH de `0.0.0.0/0`. Recebem uma lista vazia (`sl-empty`, com `security_lists: none`) ou a lista do seu papel (seção 8.1). Subnets reaproveitadas mantêm suas route tables e Security Lists intactas.

### 7.3 Planejamento de IPs (validado antes de criar)

- Subnets contidas nos CIDRs da VCN e sem sobreposição entre si, nem com subnets existentes (modo `extend`).
- `services_cidr` (e `pods_cidr`, no Flannel) sem sobreposição com a VCN.
- `workers`: IPs utilizáveis (total − 3 reservados pela OCI) ≥ soma dos `size`.
- `pods` (VCN-Native): IPs utilizáveis ≥ Σ(`size` × `max_pods_per_node`). Com folga menor que 20%, a ferramenta emite um aviso.

## 8. Segurança

`security.nsgs` (padrão `true`) e `security.security_lists` (`none`, `stateful` ou `stateless`) são independentes. A OCI permite um pacote quando um NSG **ou** uma Security List o permite, então usar os dois não restringe mais, apenas duplica as regras. Desligar ambos é recusado quando há subnets criadas.

### 8.1 NSGs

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
| API 6443 | `0.0.0.0/0` | Só os nodes e os CIDRs de `api_allowed_cidrs` (o assistente sugere a VCN quando o endpoint é privado). `0.0.0.0/0` exige `allow_public_api_from_anywhere: true` |
| Security list padrão da VCN | Herdada | Substituída por lista vazia ou pela lista do papel |

### 8.2 Security Lists (opcionais)

Geradas por [`seclists.py`](../src/oke_foundation/seclists.py) a partir da **mesma matriz** dos NSGs, uma lista por subnet criada (`sl-api`, `sl-workers`, `sl-pods`, `sl-lb`). Cada referência a NSG vira o CIDR da subnet correspondente, inclusive de subnets reaproveitadas.

- **stateful:** a OCI rastreia a conexão e libera o retorno automaticamente. Recomendado.
- **stateless:** sem rastreamento. Para cada regra TCP/UDP/all, a ferramenta gera a regra de retorno na direção oposta, com as portas de destino originais como portas de origem. ICMP 3/4 não ganha retorno. A configuração emite um aviso, porque o retorno fica liberado de forma ampla, como `0.0.0.0/0` de volta quando há saída para a internet.

Regras alteradas manualmente são detectadas e restauradas pelo `apply`. Trocar o modo depois de criar também funciona: o plano cria as novas listas, atualiza a associação das subnets e remove a lista antiga.

## 9. Validações

| Nível | Exemplos |
| --- | --- |
| Estática (`validate --offline`) | chaves desconhecidas no YAML, formato de OCIDs e CIDRs, compartment raiz, subnets obrigatórias por CNI, mesma subnet criada e reaproveitada, sobreposições, capacidade, shapes Flex sem OCPU/memória, endpoint público em subnet privada, nenhuma regra de segurança |
| Online (`validate`, `plan`, `apply`) | VCN e gateways existentes, SGW com *All Services*, sobreposição e DNS label com subnets existentes, subnet reaproveitada de outra VCN, subnets de VCNs diferentes, subnets específicas de AD, mudança de visibilidade ou CIDR de subnet criada, versão do Kubernetes disponível, imagem compatível com versão e arquitetura do shape (x86, ARM, GPU), ADs, recursos gerenciados duplicados, troca de CNI |
| Limites de serviço (`plan`, `apply`) | o que o plano **cria** precisa caber nos limites da conta: VCN, NAT, Internet e Service Gateway, clusters OKE, OCPU e memória por família de shape Flex (somando os ADs do node pool). Os nomes dos limites são descobertos pelas definições da própria conta (`limits.py`). Se a leitura falhar ou um limite não for identificado, o plano só avisa: a verificação nunca bloqueia por erro próprio |

A route table e a security list padrão de uma VCN herdam as tags da VCN, inclusive `okef-key`. A descoberta ignora recursos cujo tipo não corresponde ao `okef-key`, e o `destroy` não os remove: a OCI apaga os dois junto com a VCN.

## 10. Testes

```bash
pip install -e '.[dev]'
pytest
```

- `test_config.py` / `test_rules.py`: validação estática, matriz de regras e seleção de imagem.
- `test_lifecycle.py`: fluxos completos pela CLI contra a OCI simulada, incluindo criação nos três modos, idempotência, retomada após falha, correção de drift, resize, troca de CNI bloqueada, remoção de órfãos e `destroy` sem tocar recursos pré-existentes. A simulação recusa operações fora de ordem, como OCI: remover VCN com dependentes ou NSG referenciado por outro.
- `test_security_and_reuse.py`: Security Lists stateful/stateless, troca de modo após criar, drift, reaproveitamento parcial de subnets, nomes personalizados e sugestão de CIDRs.
- `test_wizard.py`: o assistente com respostas roteirizadas (caminho recomendado, escolhas personalizadas, respostas inválidas, VCN existente com subnet reaproveitada, cancelamento), além do comando `versions` e da detecção de autenticação.
- `test_oci_gateway.py`: montagem dos modelos do SDK (cluster e node pool por CNI, subnets, ida e volta das regras de NSG e Security Lists, lotes de 25 regras), com os clientes OCI substituídos por mocks.

## 11. Pendências antes de produção

1. **Execução contra uma tenancy de teste**, pelo Cloud Shell, com o `wizard` e os 5 exemplos, incluindo `destroy`. Também é preciso confirmar no Cloud Shell real a detecção de autenticação e região, e a versão do Python. Os pontos com maior risco de divergência em relação à API real:
   - nomes das imagens OKE usados na seleção automática;
   - estados de ciclo de vida usados pelos waiters;
   - `entity_type` retornado nos work requests de cluster e node pool;
   - *node cycling* em clusters `BASIC_CLUSTER` (a documentação da Oracle o associa a `ENHANCED_CLUSTER`; em BASIC a OCI pode recusar o update ou trocar a configuração só para nodes novos).
2. Sem trava para `apply` concorrente na mesma implantação, e sem verificação prévia de limites de serviço (quotas).
3. Conferir as regras de NSG novamente contra a documentação Oracle vigente.
4. Policies IAM mínimas por cenário, documentadas no README (rede e cluster em compartments diferentes).

## 12. Licenciamento

O código é original e não copia o script de referência (GPL-3.0), portanto não herda essa licença. **Falta escolher a licença do repositório.** Sugestão: Apache-2.0 ou UPL-1.0.

## 13. Roadmap

| Fase | Entrega |
| --- | --- |
| 1-2 ✅ | Rede (`create`/`extend`/`existing`), NSGs por CNI, cluster e node pools, plan/apply/destroy |
| 3 | Validação em tenancy real, virtual node pools (VCN-Native + `ENHANCED_CLUSTER`), policies IAM opcionais |
| 4 | Add-ons do cluster, bastion opcional, upgrade de versão |
