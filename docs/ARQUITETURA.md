# Oracle OKE Foundation: arquitetura e experiência de execução

> **Status:** proposta (Fase 0). Este documento define o desenho antes da escrita de código.
> As seções marcadas com **[DECISÃO]** aguardam confirmação.

## 1. Objetivo e escopo

Ferramenta reutilizável para qualquer tenancy, compartment ou região OCI que:

1. **Prepara a fundação de rede do OKE.** Pode criar uma rede nova, complementar uma VCN existente ou apenas validar e reutilizar subnets prontas.
2. **Cria um cluster OKE (opcional)** com escolha explícita do CNI, `FLANNEL_OVERLAY` ou `OCI_VCN_IP_NATIVE`, além de node pools gerenciados e, quando suportado, virtual node pools.

Fora do escopo inicial: add-ons de cluster, GitOps, observabilidade, IAM de workloads e bastion. Esses itens entram no roadmap (seção 12).

Inspiração: [wuilber002/oci-oke-net-to-custom-cluster](https://github.com/wuilber002/oci-oke-net-to-custom-cluster), um script Python que cria subnets, route tables e security lists em uma VCN existente.

## 2. [DECISÃO] Motor de provisionamento

| Critério | Python + OCI SDK (base atual) | **Terraform/OpenTofu + provider OCI (recomendado)** | Encapsular `oracle-terraform-modules/terraform-oci-oke` |
| --- | --- | --- | --- |
| Estado / reconciliação | Precisa ser implementado | Nativo (state + refresh) | Nativo |
| `plan` / detecção de diferenças | Precisa ser implementado | Nativo | Nativo |
| Reexecução idempotente | Precisa ser implementada | Nativa | Nativa |
| Remoção com ordem de dependências | Manual (lista de OCIDs) | `destroy` segue o grafo | Nativa |
| Execução sem instalar nada (OCI Resource Manager) | Não | Sim (stack + `schema.yaml`) | Sim |
| Controle sobre topologia e regras | Total | Total | Limitado a muitas variáveis de terceiros |
| Esforço inicial | Alto (reescrever reconciliação) | Médio | Baixo, porém com mais acoplamento |
| Licença | GPL-3.0, se o código for derivado | Livre (código novo) | UPL-1.0 |

**Recomendação: Terraform (compatível com OpenTofu), com módulos próprios.**
Quatro das sete lacunas identificadas no script original (estado, `plan`, idempotência e rollback seguro) passam a ser resolvidas pelo próprio motor, sem código adicional. O OCI Resource Manager permite executar a mesma stack pelo Console, o que é relevante em clientes sem estação de trabalho preparada.

Por que não apenas encapsular o módulo oficial `terraform-oci-oke`: ele é amplo (bastion, operator, IAM, add-ons) e opinativo na topologia. O objetivo aqui é uma fundação enxuta e auditável. Ele continua sendo a referência para conferir regras e defaults.

## 3. Cenários suportados

Dois eixos independentes: **modo de rede** × **criar cluster?**

| `network.mode` | O que faz | Recursos gerenciados (removidos no `destroy`) |
| --- | --- | --- |
| `create` | Cria VCN, IGW, NAT, SGW, route tables, NSGs e subnets | Todos |
| `extend` | Usa uma VCN existente e descobre seus gateways. Cria subnets, route tables e NSGs (equivale ao script original) | Apenas subnets, RTs e NSGs criados |
| `existing` | Recebe os OCIDs das subnets prontas, valida e, opcionalmente, cria NSGs | Apenas NSGs criados (se houver) |

| Cenário | `network.mode` | `cluster.enabled` | Exemplo |
| --- | --- | --- | --- |
| Somente fundação de rede | `create` ou `extend` | `false` | `examples/01-rede-nova-somente.tfvars` |
| Cluster em infraestrutura existente | `existing` | `true` | `examples/02-rede-existente-flannel.tfvars` |
| Provisionamento completo | `create` | `true` | `examples/03-completo-vcn-native.tfvars` |

Princípio: **recursos descobertos via `data source` nunca entram no state.** Por isso o `destroy` remove somente o que a ferramenta criou, o que resolve a limitação do rollback por lista de OCIDs.

Separação de camadas: quem quiser isolar o ciclo de vida da rede e do cluster roda a stack duas vezes, com states separados. Primeiro `mode=create, cluster=false`, depois `mode=existing, cluster=true`, consumindo os outputs da primeira execução. Esse padrão é recomendado em produção, porque um `destroy` do cluster não alcança a rede.

## 4. Experiência de execução

### 4.1 CLI (Terraform/OpenTofu local, Cloud Shell ou pipeline)

```bash
cd stacks/oke-foundation
terraform init                      # backend OCI Object Storage (opcional)
terraform plan  -var-file=examples/03-completo-vcn-native.tfvars -out=tfplan
terraform apply tfplan
terraform output -json > oke-foundation.outputs.json
```

O fluxo é deliberadamente o padrão do Terraform: **validar → planejar → revisar → aplicar**. Nenhuma alteração acontece sem `plan` revisável. O aviso de isenção de responsabilidade do script original passa para o README e para o `schema.yaml`, deixando de ser um prompt interativo, que bloqueia pipelines.

Autenticação: os mecanismos do provider OCI, sem código próprio. São eles `api_key` (`~/.oci/config`), `instance_principal`, `resource_principal` e `security_token`. No Cloud Shell, `auth = "InstancePrincipal"` substitui a leitura manual do delegation token feita no script original.

### 4.2 OCI Resource Manager

- Release empacotada em `.zip` com `schema.yaml`, contendo formulário com seções condicionais: o modo de rede exibe os campos correspondentes, e o CNI exibe a subnet de pods.
- Botão *Deploy to Oracle Cloud* no README.

### 4.3 Saídas

- OCIDs de VCN, subnets, NSGs, cluster e node pools.
- Comando pronto `oci ce cluster create-kubeconfig ...`.
- Resumo da capacidade de IPs por subnet (relevante para VCN-Native).

## 5. Estrutura do repositório

```
oracle-oke/
├── README.md
├── docs/
│   └── ARQUITETURA.md
├── modules/
│   ├── network/              # create | extend | existing; subnets, RTs, NSGs
│   ├── cluster/              # oci_containerengine_cluster (CNI, endpoint, tipo)
│   ├── node-pool/            # managed node pools (for_each)
│   └── virtual-node-pool/    # somente OCI_VCN_IP_NATIVE + ENHANCED
├── stacks/
│   └── oke-foundation/       # root module: composição + feature flags
│       ├── versions.tf  providers.tf  variables.tf  main.tf  outputs.tf
│       ├── schema.yaml       # UI do OCI Resource Manager
│       └── examples/*.tfvars
├── tests/                    # terraform test (.tftest.hcl) com mock_provider
└── .github/workflows/        # fmt, validate, tflint, test, trivy/checkov
```

## 6. Contrato de configuração

Visão resumida das variáveis do root module. Os nomes são finais. Os defaults ainda podem ser ajustados.

```hcl
# ---- Contexto ---------------------------------------------------------------
region                 = "sa-saopaulo-1"
compartment_ocid       = "ocid1.compartment.oc1..xxxx"   # destino dos recursos
network_compartment_ocid = null                           # default: compartment_ocid
name_prefix            = "prd-oke"
freeform_tags          = { "managed-by" = "oracle-oke" }

# ---- Rede -------------------------------------------------------------------
network = {
  mode = "create"              # create | extend | existing

  # create
  vcn_cidrs = ["10.0.0.0/16"]
  # extend
  vcn_ocid  = null
  # existing
  subnet_ocids = { api = null, workers = null, pods = null, lb = null }

  # create | extend: subnets a criar (CIDRs dentro da VCN, sem sobreposição)
  subnets = {
    api     = { cidr = "10.0.0.0/28",   public = false }
    lb      = { cidr = "10.0.1.0/24",   public = true  }
    workers = { cidr = "10.0.16.0/20",  public = false }
    pods    = { cidr = "10.0.64.0/18",  public = false }  # ignorada se FLANNEL
  }
}

# ---- Acesso (restritivo por padrão) ------------------------------------------
access = {
  api_allowed_cidrs          = []      # vazio = API acessível só de dentro da VCN
  lb_allowed_cidrs           = ["0.0.0.0/0"]
  lb_allowed_ports           = [80, 443]
  worker_ssh_allowed_cidrs   = []      # vazio = sem regra de SSH
  workers_internet_egress    = true    # via NAT; false = apenas OSN/OCIR
}

# ---- Cluster (opcional) -----------------------------------------------------
cluster = {
  enabled            = true
  name               = "prd-oke"
  kubernetes_version = "v1.34.1"        # validado contra cluster_option
  type               = "BASIC_CLUSTER"  # ENHANCED_CLUSTER exigido p/ virtual nodes
  cni_type           = "OCI_VCN_IP_NATIVE" # ou FLANNEL_OVERLAY (imutável após criar)
  public_api_endpoint = false
  pods_cidr          = "10.244.0.0/16"  # só FLANNEL_OVERLAY
  services_cidr      = "10.96.0.0/16"
  kms_key_ocid       = null             # criptografia de secrets (opcional)
}

node_pools = {
  general = {
    shape             = "VM.Standard.E5.Flex"
    ocpus             = 2
    memory_gbs        = 16
    size              = 3
    availability_domains = []           # vazio = todos os ADs da região
    max_pods_per_node = 31              # só VCN-Native
    boot_volume_gbs   = 100
    image_ocid        = null            # null = imagem OKE mais recente compatível
    labels            = {}
  }
}

virtual_node_pools = {}                  # exige OCI_VCN_IP_NATIVE + ENHANCED_CLUSTER
```

## 7. Topologia de rede por CNI

### 7.1 Subnets

| Subnet | Flannel | VCN-Native | Pública? | Tamanho sugerido | Observação |
| --- | --- | --- | --- | --- | --- |
| `api` | Obrigatória | Obrigatória | Configurável (default privada) | /28 | Endpoint da API Kubernetes |
| `workers` | Obrigatória | Obrigatória | Privada | /20 | Um IP por node (+ VNICs secundárias no Native) |
| `pods` | **Não usada** | **Obrigatória** | Privada | /18 ou maior | Ver capacidade em 7.3 |
| `lb` | Obrigatória | Obrigatória | Configurável (default pública) | /24 | LBs e NLBs criados pelo `Service type=LoadBalancer` |

Todas são **regionais** (sem AD fixo). `dns_label` é derivado do nome, com override opcional.

### 7.2 Route tables

| Route table | Destino | Alvo | Usada por |
| --- | --- | --- | --- |
| `rt-public` | `0.0.0.0/0` | Internet Gateway | `lb` pública, `api` pública |
| `rt-private` | `0.0.0.0/0` | NAT Gateway (omitido se `workers_internet_egress=false`) | `workers`, `pods`, `api` privada |
| `rt-private` | `All <region> Services in Oracle Services Network` | Service Gateway | idem |

Correção em relação ao original: a rota pública apontava o SGW para *Object Storage* apenas. Subnets públicas não precisam de rota para o SGW (o tráfego sai pelo IGW). Subnets privadas usam *All Services*, necessário para OCIR, Object Storage e o control plane.

### 7.3 Planejamento de IPs

- **Flannel:** `pods_cidr` e `services_cidr` não podem sobrepor nenhum CIDR da VCN, nem redes alcançáveis via DRG ou peering. O tamanho da subnet `workers` limita apenas a quantidade de nodes.
- **VCN-Native:** cada node pré-aloca até `max_pods_per_node` IPs na subnet `pods`, distribuídos em VNICs secundárias (até 31 IPs por VNIC, e o número de VNICs depende do shape). Regra de validação:
  `IPs utilizáveis(pods) ≥ Σ(size × max_pods_per_node) × 1,2` (folga para rolling update e scaling).
  Exemplo: /18 = 16 379 IPs utilizáveis → ~440 nodes a 31 pods/node com folga.

## 8. Modelo de segurança

**NSGs são o mecanismo primário.** As security lists das subnets criadas ficam vazias (sem a default list da VCN). Isso torna as regras portáveis entre subnets e permite que o OKE gerencie as regras dos load balancers (`oci.oraclecloud.com/security-rule-management-mode: NSG`).

Defaults seguros, em relação ao original:

| Item | Original | Novo default |
| --- | --- | --- |
| SSH nos workers | `0.0.0.0/0:22` | **Sem regra**. Habilitado só com `worker_ssh_allowed_cidrs` |
| API 6443 | `0.0.0.0/0` | **Apenas VCN**. CIDRs externos explícitos via `api_allowed_cidrs` |
| `0.0.0.0/0` na API | Implícito | Bloqueado por validação, salvo `allow_public_api_from_anywhere = true` |
| Saída dos workers para a internet | Sempre | Configurável (`workers_internet_egress`) |

### 8.1 Regras por NSG

Fonte: [Network Resource Configuration for Cluster Creation](https://docs.oracle.com/en-us/iaas/Content/ContEng/Concepts/contengnetworkconfig.htm). As regras devem ser conferidas novamente na implementação (Fase 1).

**`nsg-api`**

| Dir. | Origem/Destino | Protocolo/Porta | CNI |
| --- | --- | --- | --- |
| In | `nsg-workers` | TCP 6443, TCP 12250, ICMP 3/4 | ambos |
| In | `nsg-pods` | TCP 6443, TCP 12250 | Native |
| In | `api_allowed_cidrs` | TCP 6443 | ambos |
| Out | OSN (All Services) | TCP 443 | ambos |
| Out | `nsg-workers` | TCP all, ICMP 3/4 | ambos |
| Out | `nsg-pods` | all | Native |

**`nsg-workers`**

| Dir. | Origem/Destino | Protocolo/Porta | CNI |
| --- | --- | --- | --- |
| In | `nsg-workers` | all (inclui VXLAN UDP 8472 do Flannel) | ambos |
| In | `nsg-api` | TCP all | ambos |
| In | `nsg-pods` | all | Native |
| In | `nsg-lb` | TCP 30000-32767, TCP 10256 (health check) | ambos |
| In | `0.0.0.0/0` | ICMP 3/4 (Path MTU) | ambos |
| In | `worker_ssh_allowed_cidrs` | TCP 22 | opcional |
| Out | `nsg-workers` | all | ambos |
| Out | `nsg-pods` | all | Native |
| Out | `nsg-api` | TCP 6443, TCP 12250 | ambos |
| Out | OSN (All Services) | TCP all | ambos |
| Out | `0.0.0.0/0` | all (se `workers_internet_egress`) | ambos |

**`nsg-pods`** (somente VCN-Native)

| Dir. | Origem/Destino | Protocolo/Porta |
| --- | --- | --- |
| In | `nsg-workers`, `nsg-pods`, `nsg-api` | all |
| Out | `nsg-pods`, `nsg-workers` | all |
| Out | `nsg-api` | TCP 6443, TCP 12250 |
| Out | OSN (All Services) | TCP all |
| Out | `0.0.0.0/0` | all (se `workers_internet_egress`) |

**`nsg-lb`**

| Dir. | Origem/Destino | Protocolo/Porta |
| --- | --- | --- |
| In | `lb_allowed_cidrs` | `lb_allowed_ports` |
| Out | `nsg-workers` | TCP 30000-32767, TCP 10256 |

## 9. Validações

Em três níveis, todos antes de qualquer criação.

1. **Estáticas** (`variable { validation }`, falham no `plan` sem chamar a API):
   - Formato de CIDRs e OCIDs; enums (`mode`, `cni_type`, `type`).
   - `cni_type = OCI_VCN_IP_NATIVE` ⇒ subnet `pods` definida; `FLANNEL_OVERLAY` ⇒ `pods` ignorada (aviso).
   - `virtual_node_pools` não vazio ⇒ `OCI_VCN_IP_NATIVE` **e** `ENHANCED_CLUSTER`.
   - Subnets contidas na VCN e sem sobreposição entre si. Sobreposição de `pods_cidr`/`services_cidr` com a VCN, no Flannel. O Terraform não tem função nativa de sobreposição de CIDR, então a checagem é feita por aritmética de endereços (`cidrhost` + conversão para inteiro) num `locals` reutilizável.
   - `compartment_ocid` não pode ser o OCID do tenancy (regra herdada do original).
2. **Contra a OCI** (`data` sources + `precondition`):
   - `kubernetes_version` ∈ `oci_containerengine_cluster_option`.
   - Shape disponível nos ADs escolhidos (`oci_core_shapes`); imagem compatível (`oci_containerengine_node_pool_option`).
   - `extend`: VCN existe e possui NAT e SGW (o IGW só é exigido se houver subnet pública).
   - `existing`: subnets pertencem à mesma VCN, são regionais e têm a visibilidade esperada.
   - Capacidade da subnet `pods` (seção 7.3).
3. **Pós-apply** (`check` blocks): cluster `ACTIVE`, node pools com `size` nodes `ACTIVE`.

Permissões IAM não são verificáveis de forma confiável antes do `apply`. O README listará as policies mínimas por cenário, incluindo o caso de rede e cluster em compartments diferentes.

## 10. Estado, idempotência e remoção

- Backend recomendado: OCI Object Storage (backend `oci` nativo do Terraform ≥ 1.12 ou S3-compatível no OpenTofu). No Resource Manager o state é gerenciado pelo serviço.
- Reexecução: `plan` sem alterações em ambiente estável é critério de aceite em CI.
- Mudança de `cni_type` em cluster existente força *replace* do cluster. Isso é bloqueado com `lifecycle { precondition }` comparando com o valor em state, e a mensagem explica que o CNI é imutável e que é preciso criar um novo cluster.
- Remoção: `terraform destroy` respeita dependências (node pools → cluster → NSGs/subnets → RTs → gateways → VCN). Falha parcial é retomável executando de novo. Recursos descobertos (modos `extend` e `existing`) nunca são removidos.

## 11. Licenciamento

- A implementação em Terraform é código novo, escrito a partir da documentação Oracle. Não copia o script original, portanto **não herda a GPL-3.0**. O projeto original será creditado como inspiração no README.
- **[DECISÃO]** Licença do `oracle-oke`: sugestão **Apache-2.0** ou **UPL-1.0** (a mesma dos módulos Oracle).
- Se algum trecho do original for reaproveitado literalmente, o repositório passa a exigir GPL-3.0 e os avisos de copyright.

## 12. Roadmap

| Fase | Entrega | Critério de aceite |
| --- | --- | --- |
| 0 | Este documento + decisões | Decisões da seção 13 respondidas |
| 1 | `modules/network` (3 modos) + exemplo 01 + testes com `mock_provider` | `plan` limpo nos 3 modos; testes de validação negativos |
| 2 | `modules/cluster` + `modules/node-pool` (Flannel e Native) + exemplos 02 e 03 | Cluster `ACTIVE` em tenancy de teste, nos dois CNIs |
| 3 | `virtual-node-pool`, `schema.yaml`, release para Resource Manager, CI | Stack implantável pelo Console |
| 4 | Add-ons (`oci_containerengine_addon`), bastion opcional, policies IAM opcionais | A definir |

## 13. Decisões pendentes

1. **Motor:** Terraform com módulos próprios (recomendado), Python + SDK ou encapsular `terraform-oci-oke`?
2. **Compatibilidade:** Terraform ≥ 1.12, OpenTofu ≥ 1.8, ou ambos (ambos é viável se forem evitados recursos exclusivos)?
3. **Resource Manager** como canal de primeira classe já na Fase 3, ou apenas CLI?
4. **Tipo de cluster default:** `BASIC_CLUSTER` (sem custo de control plane) ou `ENHANCED_CLUSTER` (cobrado por cluster, necessário para virtual nodes e add-ons gerenciados)?
5. **Licença** do repositório (seção 11).
6. **Idioma:** documentação em PT-BR, com nomes de variáveis e código em inglês?
