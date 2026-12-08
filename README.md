# oracle-oke

Repositório para foundations de OKE (Oracle Container Engine for Kubernetes).

Objetivo: preparar a fundação de rede do OKE (criando uma rede nova, complementando uma VCN existente ou reutilizando subnets prontas) e, opcionalmente, criar o cluster com escolha explícita do CNI: **Flannel** (`FLANNEL_OVERLAY`) ou **OCI VCN-Native** (`OCI_VCN_IP_NATIVE`).

> Status: **Fase 0, desenho**. Veja [docs/ARQUITETURA.md](docs/ARQUITETURA.md) para a arquitetura proposta, a experiência de execução e as decisões pendentes.

Inspirado em [wuilber002/oci-oke-net-to-custom-cluster](https://github.com/wuilber002/oci-oke-net-to-custom-cluster).
