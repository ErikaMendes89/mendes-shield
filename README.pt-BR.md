# Mendes Shield

<p align="center">
  <img src="assets/mendes-shield-banner.svg" alt="Mendes Shield — Adaptive security. Explainable intelligence. Open by design." width="100%">
</p>

<p align="center"><strong>Adaptive security. Explainable intelligence. Open by design.</strong></p>
<p align="center">Segurança adaptativa. Inteligência explicável. Aberto por princípio.</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="docs/architecture/README.md">Arquitetura</a> ·
  <a href="docs/getting-started/README.md">Primeiros passos</a> ·
  <a href="docs/roadmap.md">Roadmap</a> ·
  <a href="CONTRIBUTING.md">Contribuição</a> ·
  <a href="SECURITY.md">Segurança</a>
</p>

<p align="center">
  <a href="https://github.com/ErikaMendes89/mendes-shield/actions/workflows/ci.yml"><img src="https://github.com/ErikaMendes89/mendes-shield/actions/workflows/ci.yml/badge.svg?branch=main" alt="Status da CI"></a>
  <img src="https://img.shields.io/github/languages/top/ErikaMendes89/mendes-shield?style=flat-square" alt="Linguagem principal no GitHub">
  <img src="https://img.shields.io/badge/python-3.12%2B-2563EB?style=flat-square" alt="Python 3.12 ou mais recente">
  <img src="https://img.shields.io/badge/status-foundation-1E293B?style=flat-square" alt="Etapa de fundação">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licen%C3%A7a-AGPL--3.0--only-06B6D4?style=flat-square" alt="Licença: AGPL-3.0-only"></a>
</p>

O Mendes Shield é um projeto inicial de pesquisa e engenharia em cibersegurança que investiga detecção comportamental explicável de anomalias em aplicações HTTP e APIs. A proposta é complementar WAFs existentes com telemetria que preserve a privacidade e sinais revisados por pessoas. O projeto é licenciado exclusivamente sob a GNU Affero General Public License v3.0 (AGPL-3.0-only); consulte o arquivo [LICENSE](LICENSE).

> [!IMPORTANT]
> **Somente fundação.** O repositório oferece uma API FastAPI mínima com endpoints de saúde e prontidão. Ainda não implementa detecção de anomalias, ingestão de telemetria, integração com WAF ou mitigação de DDoS. Não utilize como controle de segurança em produção.

## Funcionalidades atuais

| Capacidade | Situação |
| --- | --- |
| Endpoints de saúde e prontidão em FastAPI | Implementados |
| Documentação OpenAPI | Implementada |
| Desenvolvimento local, Docker Compose e verificações de CI | Implementados |
| Ingestão de eventos HTTP com privacidade | Planejada |
| Extração de atributos temporais e detecção de anomalias | Planejadas |
| Alertas com evidências e recomendações revisadas por pessoas | Planejados |
| Adaptadores para WAF e painel operacional | Planejados |

Itens planejados são objetivos, não funcionalidades entregues. Consulte o [roadmap público](docs/roadmap.md).

## Proposta de arquitetura

A API atual é independente do pipeline analítico proposto abaixo. O diagrama descreve uma direção futura, não componentes implantados.

```mermaid
flowchart LR
  Cliente[Clientes HTTP] --> WAF[Proxy reverso / WAF existente]
  WAF --> App[Aplicação protegida]
  WAF -. Metadados sanitizados .-> Coletor[Coletor de eventos]
  Coletor --> Fila[Fluxo limitado de eventos]
  Fila --> Features[Atributos por janela temporal]
  Features --> Modelo[Baseline estatística + ML]
  Modelo --> Alertas[Evidências e alertas]
  Alertas --> Revisao[Revisão humana]
  Revisao -. Somente política aprovada .-> WAF
```

O desenho mantém a análise assíncrona e isolada de falhas da rota de requisições protegida. O padrão é observação, minimização de dados pessoais e ausência de bloqueio autônomo. Consulte a [visão de arquitetura](docs/architecture/README.md), o [projeto de segurança](docs/security/README.md) e os [princípios de avaliação de ML](docs/machine-learning/README.md).

## Início rápido

Requisitos: Python 3.12+ e [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ErikaMendes89/mendes-shield.git
cd mendes-shield
uv sync --dev
uv run uvicorn mendes_shield.main:app --reload
```

Acesse `http://127.0.0.1:8000/health`, `/ready` ou `/docs`. Esses endpoints confirmam que a API de fundação está servindo; não indicam capacidade de detectar ameaças.

Para executar a fundação em Docker:

```bash
docker compose up --build
```

Verificações de desenvolvimento:

```bash
uv run pytest
uv run ruff check .
uv run mypy src
```

Consulte o guia de [primeiros passos](docs/getting-started/README.md) para detalhes.

## Contribuição e governança

O aceite de contribuições externas de código está temporariamente pausado durante a revisão do processo de contribuição. Essa pausa não restringe os direitos concedidos pela licença AGPL-3.0-only. Discussões de arquitetura, comentários sobre o modelo de ameaças e sugestões de documentação são bem-vindos nas GitHub Issues. Leia [CONTRIBUTING.md](CONTRIBUTING.md), a [governança](GOVERNANCE.md) e o [Código de Conduta](CODE_OF_CONDUCT.md) antes de participar.

## Segurança

Não há versão de produção suportada nem SLA de resposta a incidentes. Não publique detalhes de vulnerabilidades, credenciais ou telemetria privada em issues públicas. Consulte [SECURITY.md](SECURITY.md) para orientações de divulgação responsável.

## Licença

Este projeto é licenciado exclusivamente sob a **GNU Affero General Public License v3.0 (AGPL-3.0-only)**. O texto integral está em [LICENSE](LICENSE).

---

Mantido pela **Mendes Tech**. Projeto independente, sem afiliação ao Google ou ao Google Cloud Armor.
