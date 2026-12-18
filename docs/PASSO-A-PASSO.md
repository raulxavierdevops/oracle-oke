# Passo a passo: OKE pelo Cloud Shell, sem credenciais

O `oke-foundation` usa a **sessão já autenticada** do ambiente. No **OCI Cloud Shell** você já está logado: não há chave, token ou arquivo de configuração para criar, e **nenhuma credencial é gravada** pela ferramenta.

> Ferramenta não oficial, sem suporte da Oracle. Use primeiro em um compartment de testes.

## 1. Pré-requisitos

Confira estes itens antes de começar. Eles evitam os erros mais comuns.

| Item | Como conferir | Se faltar |
| --- | --- | --- |
| Permissões | administrador da tenancy, ou as políticas abaixo | peça ao administrador |
| Policy de serviço do OKE | Identity → Policies, no compartment raiz: regra `Allow service OKE to manage all-resources in tenancy` | um administrador cria (uma vez por tenancy) |
| Limites de serviço | Console → Governança → **Limites, cotas e uso**, ou o comando abaixo | Pay As You Go ou pedido de aumento; veja a tabela |
| Ambiente Python ativo | o prompt mostra `(okef)` | `source ~/okef/bin/activate` (a cada sessão nova do Cloud Shell) |
| Chave SSH (opcional) | não é requisito: só se você liberar SSH nos nodes | o assistente gera em `~/.oke-foundation/auth/<implantação>/` |

### Permissões

O seu usuário precisa pertencer a um grupo com permissão para criar os recursos. Peça ao administrador da tenancy, trocando `<grupo>` e `<compartment>`:

```
Allow group <grupo> to use cloud-shell in tenancy
Allow group <grupo> to inspect compartments in tenancy
Allow group <grupo> to inspect limits in tenancy
Allow group <grupo> to inspect resource-availability in tenancy
Allow group <grupo> to manage virtual-network-family in compartment <compartment>
Allow group <grupo> to manage cluster-family in compartment <compartment>
Allow group <grupo> to manage instance-family in compartment <compartment>
```

Além das permissões do seu grupo, a **tenancy** precisa, uma única vez, da *policy de serviço do OKE*, que autoriza o próprio serviço a ler os dados da tenancy. Ela é criada automaticamente na primeira vez que alguém usa o OKE pelo Console; numa tenancy nova, um administrador cria no **compartment raiz** (Identity → Policies), por exemplo com o nome `oke-service`:

```
Allow service OKE to manage all-resources in tenancy
```

Sem ela, a OCI responde `Unable to retrieve required tenancy details - please ensure OKE service policy is set up correctly`.

As duas linhas de `inspect` sobre limites servem para a ferramenta conferir os limites antes de criar. Sem elas, o plano só avisa que não conseguiu verificar. Administradores da tenancy já têm todas essas permissões. As políticas oficiais e as variações (por exemplo, rede e cluster em compartments diferentes) estão em [Policy Configuration for Cluster Creation and Deployment](https://docs.oracle.com/en-us/iaas/Content/ContEng/Concepts/contengpolicyconfig.htm).

### Limites de serviço (contas Free Tier)

O `plan` confere os limites da conta antes de criar qualquer coisa. Se algo não couber, ele para com um erro e diz como seguir, em vez de falhar no meio do `apply`. O que costuma limitar:

| Recurso | Free Tier (sem Pay As You Go) | Como seguir |
| --- | --- | --- |
| NAT Gateway | geralmente **0** | `access.workers_internet_egress: false` (os nodes usam OKE e OCIR pelo Service Gateway, sem internet), ou migrar para Pay As You Go |
| Nodes A1 (ARM) | 4 OCPU e 24 GB no total | por exemplo, 2 nodes de 2 OCPU e 12 GB |
| Outros shapes (E5, E4, ...) | geralmente 0 | use `VM.Standard.A1.Flex` |
| Cluster | só o tipo **Basic** é gratuito | `cluster.type: BASIC_CLUSTER` (o padrão) |

Migrar para Pay As You Go mantém os recursos Always Free sem custo e libera os outros limites. O NAT Gateway não é cobrado. Para ver o limite de NAT no Cloud Shell:

```bash
oci limits value list --compartment-id $OCI_TENANCY --service-name vcn --all --query "data[?contains(name,'nat')]" --output table
```

### Chave SSH (opcional)

A chave **não é requisito do deployment**: o cluster é administrado com `kubectl`, e o node pool é criado sem chave quando você não libera SSH. Se liberar, cada implantação tem o próprio par de chaves RSA, guardado **fora do repositório**, na pasta `auth`:

```
~/.oke-foundation/auth/<implantação>/
├── id_rsa       chave privada: fica só aqui (permissão 600)
└── id_rsa.pub   chave pública: vai para os nodes
```

- O assistente gera o par quando você responde "s" em "Liberar SSH nos worker nodes?". A pasta tem permissão 700 (só o seu usuário entra).
- O `oke-foundation.yaml` só aponta para o arquivo público (`ssh_public_key_file`); a chave privada nunca é copiada para o YAML nem enviada à OCI.
- Depois do `apply`, o comando `output` mostra o `ssh -i ...` pronto para usar.
- O `destroy` **não apaga** a chave; ele mostra o comando para apagar, se você não for mais usá-la.

Para gerar manualmente (troque `oke-dev` pelo nome da implantação):

```bash
mkdir -p -m 700 ~/.oke-foundation/auth/oke-dev && ssh-keygen -t rsa -b 4096 -N "" -C oke-foundation-oke-dev -f ~/.oke-foundation/auth/oke-dev/id_rsa
```

Para usar uma chave que você já tem, informe o caminho do `.pub` quando o assistente pedir, ou no YAML: `ssh_public_key_file: ~/.ssh/minha_chave.pub`.

**Guarde uma cópia da chave privada.** O Cloud Shell apaga a pasta pessoal após cerca de 6 meses sem uso. Sem a chave privada, não dá para entrar nos nodes por SSH; nesse caso, gere uma chave nova e rode `apply`, que troca a chave com a substituição gradual dos nodes.

Os nodes ficam numa subnet privada: o acesso SSH vem de dentro da VCN (rede privada do Cloud Shell ou bastion). Por isso, o assistente sugere o CIDR da VCN, e não o seu IP.

## 2. Abrir o Cloud Shell

No Console da OCI, selecione a **região** onde o cluster será criado e clique no ícone **Cloud Shell** (`>_`), no canto superior direito. O assistente usa essa região como padrão.

## 3. Instalar (uma única vez)

Confira a versão do Python, que precisa ser 3.11 ou superior (o Cloud Shell já vem com 3.12):

```bash
python3 --version
```

Clone o repositório:

```bash
git clone https://github.com/raulxavierdevops/oracle-oke.git
```

Crie um ambiente isolado e instale:

```bash
python3 -m venv ~/okef && source ~/okef/bin/activate && pip install ./oracle-oke
```

Se o repositório for privado, o `git clone` vai pedir autenticação no GitHub. Alternativa: baixe o `.zip` do repositório e envie pelo menu do Cloud Shell (⚙ → *Upload*), depois rode `unzip` e o `pip install`.

Nas próximas sessões, basta reativar o ambiente:

```bash
source ~/okef/bin/activate
```

## 4. Responder o assistente

```bash
oke-foundation wizard
```

Em cada pergunta, **Enter aceita o valor recomendado** mostrado entre colchetes. Ctrl+C cancela sem criar nada.

| Passo | O que é perguntado | Recomendado (Enter) | Alternativas |
| --- | --- | --- | --- |
| 1. Ambiente | região | região do Cloud Shell | qualquer região |
| 2. Nome | prefixo dos recursos | `oke-dev` | qualquer nome (2-30 caracteres) |
| 3. Compartment | destino | (sem padrão) | escolher na lista, filtrar digitando parte do nome ou colar o OCID |
| 4. CNI | rede dos pods | VCN-Native | Flannel |
| 5. Rede | VCN | criar nova, `<nome>-vcn`, `10.0.0.0/16` | usar VCN existente da lista (ou colar o OCID) |
| | endpoint da API | privado | público |
| | load balancers | públicos | privados |
| | subnets | nomes e blocos sugeridos (sem colidir com subnets existentes) | editar nome, CIDR e visibilidade de cada uma; reaproveitar subnets existentes da VCN |
| 6. Segurança | onde ficam as regras | NSGs | NSGs + Security Lists, ou só Security Lists, nos modos stateful ou stateless |
| 7. Acesso | quem acessa a API e os LBs, saída para internet, SSH | API privada: a própria VCN; LB aberto em 80/443; saída via NAT; sem SSH | CIDRs, portas, SSH com chave |
| 8. Cluster | criar agora? | sim, **versão mais recente da lista** | outra versão da lista; Enhanced; ou não criar (só a rede) |
| 9. Node pool | nome, shape e tamanho | nome `<cluster>-np1`; mínimo funcional: `VM.Standard.E5.Flex`, 1 OCPU, 8 GB, 1 node | qualquer nome; outros shapes (ARM, Intel); mais OCPU, memória e nodes (3+ para alta disponibilidade) |

Ao final, a configuração é gravada em `oke-foundation.yaml`, um arquivo legível que você pode revisar e versionar. Ele contém apenas OCIDs e parâmetros, nunca credenciais.

Para conferir as versões do Kubernetes antes de começar:

```bash
oke-foundation versions
```

## 5. Revisar o plano e criar

O assistente oferece mostrar o plano na hora. Você também pode fazer isso depois:

```bash
oke-foundation plan -c oke-foundation.yaml
```

```
  + vcn.main               oke-dev-vcn                        10.0.0.0/16
  + nsg.workers            oke-dev-nsg-workers                13 regra(s)
  + subnet.workers         oke-dev-sn-workers                 10.0.16.0/20 (privada)
  + cluster.main           oke-dev                            BASIC_CLUSTER, OCI_VCN_IP_NATIVE, v1.34.1, endpoint privado
  ...
Resumo: 18 a criar, 0 a alterar, 0 a remover ...
```

Nada é criado até você digitar `sim`:

```bash
oke-foundation apply -c oke-foundation.yaml
```

A criação do cluster e dos nodes leva de 10 a 20 minutos. Se algo falhar no meio, rode o `apply` de novo: ele continua de onde parou, sem duplicar recursos.

## 6. Acessar o cluster

O `apply` imprime, e `oke-foundation output -c oke-foundation.yaml` repete, o comando para gerar o kubeconfig. No Cloud Shell, `oci` e `kubectl` já estão instalados.

Gere o kubeconfig com o comando impresso. Exemplo:

```bash
oci ce cluster create-kubeconfig --cluster-id <ocid> --region <região> --file $HOME/.kube/config --token-version 2.0.0 --kube-endpoint PRIVATE_ENDPOINT
```

Depois, confira os nodes:

```bash
kubectl get nodes
```

**Endpoint privado:** o Cloud Shell só alcança a API pela rede privada da VCN. No Cloud Shell, abra o menu **Network** → *Ephemeral private network setup* e escolha a VCN e uma subnet privada, por exemplo a `workers`. Para isso funcionar, o CIDR dessa subnet precisa estar em `access.api_allowed_cidrs`; o assistente já sugere a VCN inteira. As alternativas são um bastion ou uma VPN.

## 7. Alterar ou remover

- **Alterar:** edite o `oke-foundation.yaml` (por exemplo, `size` ou `name` do node pool, CIDRs de acesso ou `security_lists`) e rode `plan` e depois `apply`. Só a diferença é aplicada.
  - Shape, OCPU, memória, disco, imagem, labels, ADs e chave SSH do node pool também são aplicados: os nodes são substituídos um a um, com um node extra durante a troca. O plano avisa com "nodes substituídos gradualmente".
  - Se o plano **remover** algo, o `apply` pede o nome da implantação para confirmar. Em automação, `--auto-approve` só remove com `--allow-delete`.
  - Os nodes são criados só com IMDSv2 (o IMDSv1, endpoint legado de metadados, fica desativado). Node pools criados antes dessa opção aparecem no plano com "IMDSv1: desativar" e são corrigidos com a troca gradual dos nodes.
  - Não altere nem apague o `instance_id`: é ele que identifica os recursos desta configuração. Outra configuração com o mesmo nome de implantação é bloqueada no `plan`.
- **Remover:**

  ```bash
  oke-foundation destroy -c oke-foundation.yaml
  ```

  O comando pede o nome da implantação para confirmar. Remove **apenas** o que a ferramenta criou: VCNs, gateways e subnets reaproveitados não são tocados. Antes, apague os Services `LoadBalancer` e os PVCs no Kubernetes, porque os load balancers e volumes criados pelo cluster impedem a remoção das subnets.

## Dados sensíveis

A ferramenta não grava credenciais: usa a sessão do Cloud Shell ou do OCI CLI. Mesmo assim, dois tipos de arquivo identificam a sua tenancy e **não devem ir para um repositório Git**:

| Arquivo | Conteúdo |
| --- | --- |
| `oke-foundation.yaml` (ou o nome que você escolher) | OCIDs de compartments, VCNs e subnets; CIDRs liberados; chave SSH **pública** |
| `.oke-foundation/<implantação>.json` | OCIDs de todos os recursos criados |
| `~/.oke-foundation/auth/<implantação>/id_rsa` | chave SSH **privada** dos nodes (só se você liberou SSH) |

Esses arquivos são gravados com permissão só para o seu usuário (600). Se forem gravados dentro de um repositório Git sem estar no `.gitignore`, a ferramenta avisa. O `.gitignore` deste repositório já ignora esses arquivos, chaves (`*.pem`, `id_rsa*`, `.oci/`) e kubeconfig.

A chave privada SSH gerada pelo assistente fica só em `~/.oke-foundation/auth/<implantação>/`, no Cloud Shell, sem senha. Não a copie para repositórios nem a compartilhe; o `.gitignore` também ignora qualquer pasta `auth/` copiada por engano para o repositório.

## Problemas comuns

| Mensagem | Causa | Solução |
| --- | --- | --- |
| `Directory './oracle-oke' is not installable` | a pasta não tem o código (por exemplo, o branch clonado ainda não tem o projeto) | confira se existe `~/oracle-oke/pyproject.toml` |
| `No module named 'yaml'` ou `Defaulting to user installation` | o ambiente `okef` não está ativo | `source ~/okef/bin/activate` e reinstale com `pip install ./oracle-oke` |
| `404 NotAuthorizedOrNotFound` ao listar compartments | falta permissão para listar compartments | cole o OCID do compartment quando o assistente pedir |
| `Unable to retrieve required tenancy details - please ensure OKE service policy is set up correctly` | falta a policy de serviço do OKE na tenancy | crie a policy `Allow service OKE to manage all-resources in tenancy` no compartment raiz (veja Permissões) |
| `Limite da conta insuficiente para NAT Gateway` | limite zerado (Free Tier) | veja a seção de limites |
| `Out of host capacity` ao criar o node pool | sem capacidade A1 disponível na região naquele momento | rode `apply` de novo mais tarde; ele continua de onde parou |

## Fora do Cloud Shell

Qualquer máquina com o **OCI CLI já configurado** funciona da mesma forma. A ferramenta detecta a autenticação disponível:

| Ambiente | Detectado por | Forçar com |
| --- | --- | --- |
| Cloud Shell | `OCI_CLI_CLOUD_SHELL` / `OCI_CLI_AUTH=instance_obo_user` | `--auth cloud_shell` |
| VM com instance principal | `OCI_CLI_AUTH=instance_principal` | `--auth instance_principal` |
| Session token (`oci session authenticate`) | `OCI_CLI_AUTH=security_token` | `--auth security_token` |
| Perfil do `~/.oci/config` | padrão | `--auth api_key --profile <perfil>` |

No Cloud Shell, a tenancy vem de `OCI_TENANCY` (ou do `tenancy` em `/etc/oci/config`), como no OCI CLI. Se a listagem de compartments falhar no assistente, cole o OCID do compartment (Console → Identity → Compartments).

## Security Lists: stateful ou stateless?

| | NSG (padrão) | Security List stateful | Security List stateless |
| --- | --- | --- | --- |
| Onde se aplica | VNICs do cluster (endpoint, nodes, pods) | toda a subnet | toda a subnet |
| Tráfego de retorno | automático | automático | precisa de regra explícita (gerada pela ferramenta) |
| Quando usar | sempre que possível | exigência de controle por subnet | exigência específica (volume altíssimo de conexões, política corporativa) |

A OCI permite um pacote quando NSGs **ou** Security Lists o permitem. Por isso, combinar os dois não restringe mais. Com `security_lists: none`, as subnets criadas recebem uma lista **vazia**, em vez da lista padrão da VCN, que libera SSH para a internet.
