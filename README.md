# AEKB — Agent Engineering Knowledge Base

<p align="center">
  <strong>A local-first engineering intelligence layer for AI coding agents.</strong><br/>
  Traceable technical evidence, reusable engineering skills, and MCP integration — in one portable toolkit.
</p>

<p align="center">
  <a href="https://github.com/Kyrollo/AEKB"><img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white"></a>
  <a href="LICENSE"><img alt="Apache 2.0" src="https://img.shields.io/badge/License-Apache--2.0-blue.svg"></a>
  <img alt="Technical Preview" src="https://img.shields.io/badge/Status-Technical%20Preview-orange">
</p>

**Author:** [Kerollos Mansour](https://github.com/Kyrollo) · **Repository:** [Kyrollo/AEKB](https://github.com/Kyrollo/AEKB)

> **What AEKB is:** an evidence and engineering-knowledge layer used by a host coding agent. The host agent remains responsible for reasoning, planning, code changes, and testing. AEKB retrieves relevant engineering material and returns structured evidence with source provenance and an explicit support state.
>
> **Preview notice:** AEKB is a technical preview. It is not production-certified and has not completed an independent third-party security assessment or Active DAST. Review [SECURITY.md](SECURITY.md) before exposing services or using it with sensitive workloads. Do not treat a successful local demo as production-readiness evidence.

---

## Contents

- [Why AEKB](#why-aekb)
- [How it works](#how-it-works)
- [Capabilities](#capabilities)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Run the demo](#run-the-demo)
- [Connect an AI coding agent](#connect-an-ai-coding-agent)
- [Use the CLI](#use-the-cli)
- [Run the API](#run-the-api)
- [Configuration and data](#configuration-and-data)
- [Project structure](#project-structure)
- [Documentation](#documentation)
- [Verification and limitations](#verification-and-limitations)
- [Security and licensing](#security-and-licensing)
- [Contributing](#contributing)
- [Author](#author)

## Why AEKB

AI coding agents can generate code quickly, but engineering work also depends on reliable source material, traceability, and knowing when the available evidence is not enough.

AEKB is designed to help with that gap:

- Retrieve relevant engineering knowledge from local indexes and knowledge packs.
- Return evidence in a structured contract instead of an untraceable paragraph.
- Preserve source and passage provenance so an agent can inspect where a claim came from.
- Make uncertainty explicit with support states such as `direct`, `partial`, `conflicting`, `insufficient`, and `out_of_scope`.
- Connect supported coding agents through project-local Skills and Model Context Protocol (MCP) configuration.
- Keep knowledge packs, indexes, model caches, and runtime state under the user's local control.

AEKB is not a replacement for engineering judgment, tests, code review, or the host agent.

## How it works

1. **Connect** a compatible coding agent to AEKB through MCP or the portable query script.
2. **Ask** the host agent an engineering question as part of its normal workflow.
3. **Retrieve** relevant sources and passages from the configured local knowledge index.
4. **Inspect** the returned evidence bundle, including source attribution and support state.
5. **Reason and act** in the host agent. The host agent decides what to do and must validate any proposed implementation.

## Capabilities

| Area | What is included |
|---|---|
| Evidence retrieval | Search, related evidence, evidence checks, source lookup, passage lookup, and example discovery |
| Retrieval modes | BM25 and hybrid retrieval paths, subject to the configured index and available model |
| Evidence contract | Structured `EvidenceBundle` responses with provenance and explicit support state |
| Agent integration | Project-local adapters for Antigravity, Codex, Claude Code, and generic Skill-compatible agents |
| MCP | Public read-only evidence surface, maintainer extensions, and legacy compatibility surface |
| Local runtime | Shared local runtime home for packs, models, indexes, caches, state, and audit records |
| HTTP API | Optional authenticated API with health/readiness and evidence endpoints |
| Storage options | SQLite baseline with optional PostgreSQL, DuckDB, and Redis integrations |
| Operations | CLI health checks, doctor checks, pack verification, install/update/uninstall workflows |

The exact available tools depend on the selected MCP surface. See [Agent Setup](docs/product/AGENT_SETUP.md).

## Architecture

The following diagrams describe the public runtime at a high level. The host agent owns the reasoning loop; AEKB owns evidence retrieval and delivery.

### Component view

```mermaid
flowchart LR
    U[Developer] --> A[AI Coding Agent]
    A -->|MCP or query bridge| I[AEKB Integration Layer]
    I --> R[AEKB Retrieval & Evidence Services]
    R --> K[Local Knowledge Packs and Indexes]
    R --> M[Local Embedding Model Cache]
    R --> S[(Runtime State and Metadata)]
    R -->|EvidenceBundle + provenance| A
    A -->|Plan, code, tests| W[Project Workspace]
```

### Evidence request flow

```mermaid
sequenceDiagram
    participant D as Developer
    participant H as Host Coding Agent
    participant M as AEKB MCP/API/CLI
    participant R as Retrieval Services
    participant K as Local Index

    D->>H: Ask an engineering question
    H->>M: Search evidence
    M->>R: Validate request and retrieval options
    R->>K: Retrieve candidate passages
    K-->>R: Ranked source passages
    R-->>M: EvidenceBundle with provenance
    M-->>H: Structured evidence and support state
    H-->>D: Explain, plan, implement, and validate
```

### Main layers

- **Integration layer:** CLI, MCP server, project-local agent adapters, and optional HTTP API.
- **Application/services layer:** evidence search, source and passage access, related evidence, examples, and evidence checks.
- **Retrieval layer:** configured lexical and dense/hybrid retrieval components.
- **Knowledge layer:** local indexes, packs, source metadata, and passage data.
- **Runtime layer:** settings, local model cache, SQLite runtime metadata, optional external storage/cache providers, and operational diagnostics.

For implementation details and boundaries, see [Architecture](docs/ARCHITECTURE.md).

## Quick start

### Requirements

- Python **3.11 or newer**.
- Windows, Linux, or macOS shell.
- Optional: Docker 24+ and Docker Compose v2.
- For dense V3.7 retrieval: the configured local ONNX embedding model and compatible index must be available.

### Windows PowerShell

```powershell
git clone https://github.com/Kyrollo/AEKB.git
cd AEKB

powershell -ExecutionPolicy Bypass -File scripts\install.ps1

.venv\Scripts\python.exe -m aekb.cli health
python examples\quickstart.py
```

### Linux / macOS

```bash
git clone https://github.com/Kyrollo/AEKB.git
cd AEKB

bash scripts/install.sh

.venv/bin/python -m aekb.cli health
.venv/bin/python examples/quickstart.py
```

The installers create a virtual environment, install the project, run dependency checks, and invoke the project doctor script. See [Cross-platform Setup](docs/runtime/CROSS_PLATFORM_SETUP.md) for platform-specific details and verification boundaries.

## Run the demo

The demo creates a temporary workspace with synthetic sample knowledge, performs a BM25 evidence query, prints a compact result, and cleans up the temporary data.

```powershell
# Windows
.venv\Scripts\python.exe examples\quickstart.py
```

```bash
# Linux / macOS
.venv/bin/python examples/quickstart.py
```

The demo does **not** include private books, proprietary knowledge packs, production indexes, or prebuilt vector databases. It validates the example path only; it does not validate a user's private corpus or production deployment.

## Connect an AI coding agent

AEKB installs project-local configuration and Skill files. It is designed to preserve unrelated agent configuration and avoid changing global home-directory settings.

### Install for one agent

```powershell
.venv\Scripts\python.exe -m aekb.cli install C:\path\to\your-project --agent antigravity --pack core --surface public
```

Supported adapter flags include:

- `antigravity`
- `codex`
- `claude-code`
- `generic`
- `all`

### Verify, update, or uninstall

```powershell
.venv\Scripts\python.exe -m aekb.cli status C:\path\to\your-project
.venv\Scripts\python.exe -m aekb.cli doctor C:\path\to\your-project

# Update the project-local integration
.venv\Scripts\python.exe -m aekb.cli update C:\path\to\your-project

# Remove only the AEKB-managed integration
.venv\Scripts\python.exe -m aekb.cli uninstall C:\path\to\your-project
```

### MCP surfaces

| Surface | Intended use |
|---|---|
| `public` | Recommended read-only evidence interface for coding agents |
| `maintainer` | Public tools plus pack and index maintenance operations |
| `legacy_v1` | Backward-compatible legacy tool surface |
| `all` | Combined tool surface |

The public surface currently exposes seven focused evidence/health tools and three MCP resources. Consult [Agent Setup](docs/product/AGENT_SETUP.md) for exact names, config formats, and integration caveats.

## Use the CLI

Examples:

```bash
# Environment and runtime health
python -m aekb.cli health

# Search for engineering evidence
python -m aekb.cli search "PostgreSQL MVCC snapshot isolation" --top-k 5

# Discover code examples
python -m aekb.cli examples "circuit breaker" --language python --top-k 3

# Check whether evidence supports a claim
python -m aekb.cli check-evidence "PostgreSQL serializable isolation prevents write skew"

# Inspect available knowledge packs
python -m aekb.cli packs list
```

Use the virtual-environment Python executable if AEKB was installed into `.venv`.

## Run the API

The HTTP API is optional. For local development:

```bash
python -m aekb.cli serve-api --host 127.0.0.1 --port 8765
```

Check service health:

```bash
curl -fsS http://127.0.0.1:8765/health
curl -fsS http://127.0.0.1:8765/ready
```

For non-loopback deployments, configure a strong `AEKB_API_TOKEN` (at least 32 characters), terminate TLS at a reverse proxy, and review the complete [Remote API Deployment](docs/runtime/REMOTE_API_DEPLOYMENT.md) and [Security Policy](docs/runtime/SECURITY_AND_LICENSING_POLICY.md). Do not expose an unauthenticated development instance to a network.

## Configuration and data

AEKB uses environment-backed settings. Common configuration areas include:

| Setting | Purpose |
|---|---|
| `AEKB_HOME` | Shared local runtime home |
| `AEKB_MODELS_DIR` | Local embedding model cache |
| `AEKB_INDEX_VERSION` | Selects the requested index version when configured |
| `AEKB_V37_INDEX_DIR` | Optional explicit V3.7 index directory |
| `AEKB_API_TOKEN` | API bearer token for non-loopback deployment |
| `AEKB_API_RATE_LIMIT_RPM` | API request rate limit |
| `AEKB_API_URL` | Remote API endpoint used by supported clients |

See [`.env.example`](.env.example) and [Cross-platform Setup](docs/runtime/CROSS_PLATFORM_SETUP.md). Never commit real secrets, personal data, private source documents, local indexes, model caches, or runtime databases.

## Project structure

```text
AEKB/
├── src/aekb/             # Python package: CLI, API, MCP, retrieval, services
├── skills/               # Reusable agent Skills
├── docs/                 # Product, architecture, runtime, and security docs
├── examples/             # Synthetic demo and quickstart
├── scripts/              # Installers, diagnostics, and pipeline utilities
├── schemas/              # Structured data contracts
├── docker/               # Container image and Compose setup
├── tests/                # Automated tests
├── models/                # Local model cache location (not for public model dumps)
├── data/                  # Local indexes and runtime data (not distributed)
├── .env.example           # Safe configuration template
├── pyproject.toml         # Package metadata and dependencies
├── requirements-lock.txt  # Locked Python dependencies
├── LICENSE                # Apache License 2.0
└── SECURITY.md            # Security reporting and policy
```

## Documentation

| Guide | What it covers |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | System layers, request lifecycle, evidence contract, and boundaries |
| [Quickstart](docs/product/QUICKSTART.md) | First run, pack checks, installation, queries, updates, and uninstall |
| [Agent Setup](docs/product/AGENT_SETUP.md) | Antigravity, Codex, Claude Code, generic agents, and MCP surfaces |
| [Cross-platform Setup](docs/runtime/CROSS_PLATFORM_SETUP.md) | Runtime home, optional services, storage, and platform notes |
| [Remote API Deployment](docs/runtime/REMOTE_API_DEPLOYMENT.md) | API endpoints, authentication, headers, rate limits, and proxy setup |
| [Troubleshooting](docs/product/TROUBLESHOOTING.md) | Common setup and runtime problems |
| [Security & Licensing](docs/runtime/SECURITY_AND_LICENSING_POLICY.md) | Security boundary, data handling, and third-party licensing |
| [Contributing](CONTRIBUTING.md) | Contribution workflow |
| [Security reporting](SECURITY.md) | How to report a vulnerability |

## Verification and limitations

- The public repository contains application code, examples, schemas, and documentation; it does not distribute private knowledge corpora or production data indexes.
- The synthetic quickstart is a demo, not a full-corpus benchmark.
- Agent integration verification varies by adapter and host application; see [Agent Setup](docs/product/AGENT_SETUP.md).
- Platform verification is not uniform. See [Cross-platform Setup](docs/runtime/CROSS_PLATFORM_SETUP.md) for the tested environments and those not yet independently verified.
- V3.7 dense retrieval requires its matching index artifacts and local embedding model. A fresh clone without those local assets should use the synthetic demo or initialize its own knowledge data.
- A technical preview should be evaluated in a controlled environment before any production use.

## Security and licensing

- Project-owned AEKB code and documentation are licensed under **Apache License 2.0**. See [LICENSE](LICENSE).
- Third-party packages, models, datasets, books, and ingested documents retain their own licenses and usage restrictions. The project license does not grant rights to redistribute third-party material.
- Never commit secrets, private corpora, user data, runtime databases, local model caches, or generated private indexes.
- Report vulnerabilities privately according to [SECURITY.md](SECURITY.md).

## Contributing

Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request. Keep changes focused, add or update tests for behavior changes, and document configuration or compatibility changes.

## Author

**Kerollos Mansour**  
GitHub: [@Kyrollo](https://github.com/Kyrollo)

---

<p align="center">
  Built to make engineering knowledge more traceable, reusable, and useful to AI coding agents.
</p>
