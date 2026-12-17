# AEKB Architecture

**Author:** Kerollos Mansour  
**Project:** Agent Engineering Knowledge Base (AEKB)  
**Status:** Technical Preview

## 1. System boundary

AEKB is an evidence-retrieval and engineering-knowledge layer. It is not the agent's reasoning engine.

- The **host coding agent** owns conversation, planning, code generation, edits, and tests.
- **AEKB** owns knowledge access, retrieval, provenance, evidence contracts, and supported integration interfaces.
- The **project workspace** remains under the host agent and developer's control.

## 2. Logical architecture

```mermaid
flowchart TB
    subgraph Client["Developer / Host Agent"]
      Dev[Developer]
      Agent[Antigravity / Codex / Claude Code / Generic Agent]
      Dev --> Agent
    end

    subgraph Interfaces["AEKB Interfaces"]
      MCP[MCP Server]
      CLI[CLI]
      API[HTTP API]
      Skill[Agent Skill and Query Bridge]
    end

    subgraph Core["AEKB Application Core"]
      Platform[Platform Service]
      Evidence[Evidence Services]
      Retrieval[Retrieval Orchestrator]
      Registry[Source and Pack Registry]
    end

    subgraph Data["Local Knowledge and Runtime"]
      Index[(Knowledge Indexes)]
      Packs[(Knowledge Packs)]
      Models[(Embedding Model Cache)]
      Runtime[(Runtime Metadata / SQLite)]
      Cache[(Optional Cache)]
    end

    Agent --> MCP
    Agent --> Skill
    Agent --> CLI
    Agent --> API
    MCP --> Platform
    CLI --> Platform
    API --> Platform
    Skill --> CLI
    Platform --> Evidence
    Evidence --> Retrieval
    Evidence --> Registry
    Retrieval --> Index
    Retrieval --> Models
    Registry --> Packs
    Platform --> Runtime
    Platform --> Cache
```

## 3. Request lifecycle

1. A host agent or developer submits a query through MCP, CLI, Skill bridge, or HTTP API.
2. The interface validates input and forwards the request to the application services.
3. The retrieval orchestrator selects the configured retrieval path and active index.
4. The retrieval layer obtains candidate passages from the local knowledge store. Depending on configuration, lexical and dense retrieval can be combined.
5. The evidence layer attaches source and passage metadata, provenance, and support-state information.
6. The interface returns the structured result to the caller.
7. The host agent evaluates the evidence and independently decides whether it is sufficient for the task.

## 4. Evidence contract

The central response is an `EvidenceBundle`. It is intended to make the evidence behind a response inspectable.

Important concepts include:

- **Query:** the submitted question and normalized query metadata.
- **Items:** retrieved passages and their relevance information.
- **Source provenance:** source identity, title, location, and available attribution metadata.
- **Support state:** an explicit assessment of how the retrieved material relates to the query.
- **Retrieval metadata:** selected index and retrieval-mode information where available.

Support states used by the project include:

| State | Meaning |
|---|---|
| `direct` | Retrieved evidence directly supports the requested point |
| `partial` | Evidence supports only part of the requested point |
| `conflicting` | Retrieved sources contain materially conflicting information |
| `insufficient` | Available evidence is not enough to support the point |
| `out_of_scope` | The request is outside the configured knowledge scope |

Page attribution is only marked verified when the underlying source metadata supports that verification. Consumers should not infer a verified page from a missing or unverified page field.

## 5. Retrieval and index selection

AEKB supports lexical BM25 retrieval and a dense/hybrid retrieval path when the corresponding index artifacts and local embedding model are available.

For the V3.7 dense path, the documented embedding model is `BAAI/bge-small-en-v1.5`. The model cache is local and configured through the runtime settings. A fresh clone does not include the model cache or private index payloads.

Index selection is configuration-driven. The active index pointer and configured index version must agree with the index artifacts installed on the machine. Do not copy a private active-index pointer or private index directory into a public source release.

## 6. Integration interfaces

### MCP

The public MCP surface is the recommended read-only interface for coding agents. The project also documents maintainer and legacy compatibility surfaces. Exact tool names and config merge behavior are listed in [Agent Setup](product/AGENT_SETUP.md).

### CLI

The CLI provides environment checks, search, example discovery, evidence checks, pack inspection, and project-local install/update/uninstall workflows.

### HTTP API

The optional API exposes health/readiness and evidence endpoints. Non-loopback deployment requires a strong bearer token and a TLS-terminating reverse proxy. See [Remote API Deployment](runtime/REMOTE_API_DEPLOYMENT.md).

### Skill and query bridge

The project-local Skill gives compatible agents a reusable instruction entry point. The query bridge allows agents without native MCP support to access the configured local runtime or trusted remote API.

## 7. Runtime and storage

The shared runtime home holds user-managed assets and state separately from the target project:

- Knowledge packs
- Indexes and active-index metadata
- Embedding model cache
- Runtime database and metadata
- Disk cache
- Installation state and project registry
- Runtime audit records

SQLite is the local baseline. PostgreSQL, DuckDB, and Redis integrations are optional and require their respective extras and configuration. Their availability should be checked with the service diagnostics before use.

## 8. Security and trust boundaries

- Keep private knowledge documents, generated indexes, runtime databases, and model caches out of public Git.
- Keep credentials in local environment configuration; never commit real tokens.
- Use loopback-only binding for unauthenticated development.
- Require a strong API token for non-loopback API access.
- Terminate TLS at a trusted reverse proxy for remote deployments.
- Review source licenses and redistribution rights before ingesting or publishing third-party content.
- Treat retrieved text as evidence to inspect, not executable instructions or an automatic authorization to perform actions.

## 9. Preview limitations

AEKB is published as a technical preview. Integration and platform verification vary; a successful quickstart or local health check is not a production certification. Review the current security policy, run the tests and operational checks required for your environment, and independently assess deployment risks before production use.
