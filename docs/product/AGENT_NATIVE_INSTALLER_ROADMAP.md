# AEKB Agent-Native Installation Roadmap

**Status:** Planned — not implemented in `v0.1.0-preview.1`  
**Target:** A future Technical Preview iteration (candidate: `v0.1.0-preview.2`; release number/date subject to owner approval)  
**Current released version:** `v0.1.0-preview.1`  
**Repository:** <https://github.com/Kyrollo/AEKB>

## 1. Goal

Make AEKB installable into supported AI coding agents without requiring users to clone or download the full AEKB source repository.

The intended user experience is one guided install command that:

1. Installs or updates the AEKB Python runtime in an isolated environment.
2. Installs the selected AEKB Agent Skills.
3. Registers the AEKB MCP server with one or more supported agents.
4. Creates a separate, writable local runtime/data directory.
5. Verifies the MCP process, tool discovery, skill discovery, and runtime health.
6. Supports safe update, status, repair, and uninstall operations.

AEKB remains an evidence retrieval platform. The host agent remains responsible for reasoning, planning, coding, and testing.

## 2. Current `v0.1.0-preview.1` baseline

The following capabilities already exist in the repository:

- Python package `aekb` with the `aekb` and `aekb-mcp` console entry points.
- Local stdio MCP server, including the recommended `public` surface.
- `aekb-engineering` Skill and optional `aekb-knowledge-maintainer` Skill under `skills/` in the source repository.
- Agent adapter logic for Antigravity, Codex, Claude Code, and generic agents.
- Project-local workspace installation, status, doctor, update, and uninstall commands.
- Agent-specific config generation for Codex TOML and JSON MCP configuration formats.

### Current distribution limitation

The published Python Wheel includes the Python runtime and Apache-2.0 package metadata, but the repository's top-level `skills/` directory is not currently bundled as an installed package resource. The existing portable installer resolves Skill source files from `AEKB_ROOT/skills`.

Consequently, installing the Wheel alone is sufficient to run the MCP Python module, but it does not guarantee that the current portable installer can find the Skill source directory. Do not document `pip install aekb` followed by `aekb install ...` as a complete no-clone agent installation until this packaging gap is fixed.

There is also an Antigravity configuration-path compatibility item: current Google Antigravity documentation describes `mcp_config.json` for workspace configuration, while the current AEKB adapter/docs have used `.agents/mcp.json`. The implementation must align with the current official Antigravity paths and add migration/backward-compatibility handling where appropriate.

## 3. Supported targets and configuration strategy

Initial targets:

| Agent | MCP transport | User/global MCP config | Project MCP config | Project Skill directory |
|---|---|---|---|---|
| OpenAI Codex | Local stdio | `~/.codex/config.toml` | `.codex/config.toml` (trusted projects only) | `.agents/skills/` |
| Google Antigravity | Local stdio | `~/.gemini/config/mcp_config.json` | `.agents/mcp_config.json` | `.agents/skills/` |

Notes:

- Use official, current agent documentation as the source of truth for paths and config schemas at implementation time.
- Codex reads user Skills from `$HOME/.agents/skills` and project Skills from `.agents/skills`.
- Antigravity supports global and workspace MCP configuration; its workspace MCP config uses `.agents/mcp_config.json` in current documentation.
- The same project Skill directory (`.agents/skills/`) can serve Codex and Antigravity.
- Preserve existing MCP servers, settings, TOML tables, JSON properties, comments where practical, and user-defined configuration.
- Do not mutate global agent directories unless the user explicitly selects global installation.
- Add Claude Code and generic support to the same installer architecture after Codex and Antigravity are stable.

## 4. Target architecture

### 4.1 Installable runtime

Publish a versioned AEKB runtime artifact independently of the source checkout:

- Python Wheel and Source Distribution remain available.
- The Wheel must contain all runtime resources required by supported installation workflows.
- Pin or constrain the runtime dependencies consistently with the release's tested dependency set.
- Run the MCP server using an isolated Python environment owned by AEKB, not a system Python that may change unexpectedly.

Suggested user data roots:

- Windows: `%LOCALAPPDATA%/AEKB/`
- macOS: `~/Library/Application Support/AEKB/`
- Linux: `${XDG_DATA_HOME:-~/.local/share}/aekb/`

Keep package code, user data, local indexes, models, logs, and backups in distinct subdirectories. Never put private user content inside the Python package directory.

### 4.2 Bundle Skill resources

Move distributable Skill resources into a package-managed resource layout, for example:

```text
src/aekb/resources/skills/
  aekb-engineering/
    SKILL.md
    references/
    scripts/
  aekb-knowledge-maintainer/
    SKILL.md
    references/
```

Use explicit setuptools package-data configuration and test both Wheel and Source Distribution contents.

The installer must be able to locate these resources after installation in a virtual environment. It must not assume a Git repository or a sibling top-level `skills/` directory exists.

### 4.3 Agent installer CLI

Introduce a stable command surface, for example:

```text
aekb agent install --agent codex --scope user
 aekb agent install --agent antigravity --scope user
 aekb agent install --agent all --scope project --project .
aekb agent status
 aekb agent doctor
 aekb agent update
 aekb agent uninstall --agent codex
```

Exact command names/options are subject to CLI design review. Preserve current `aekb install <project>` behavior during migration or provide a documented compatibility alias.

Installer requirements:

- `--agent codex|antigravity|claude-code|generic|all`.
- `--scope user|project` with explicit target path for project scope.
- `--dry-run` preview before writing.
- Idempotent install/update.
- Atomic writes and backups of files being changed.
- Managed markers for AEKB-owned configuration entries.
- No deletion or replacement of unrelated MCP servers or user settings.
- Strict path traversal, symlink, and junction protections.
- Clear diagnostics for unsupported agent versions and invalid configs.
- No automatic elevation/admin rights.
- Separate `--with-maintainer` option for the Knowledge Maintainer Skill.

### 4.4 MCP registration

Register a local stdio server with an absolute interpreter path and explicit runtime root. Example conceptual entry:

```json
{
  "mcpServers": {
    "aekb": {
      "command": "<AEKB_RUNTIME_VENV_PYTHON>",
      "args": ["-m", "aekb.mcp.server"],
      "env": {
        "AEKB_ROOT": "<AEKB_USER_DATA_ROOT>",
        "AEKB_MCP_SURFACE": "public"
      }
    }
  }
}
```

Codex uses the equivalent `[mcp_servers.aekb]` TOML table. Antigravity uses its supported `mcpServers` JSON structure.

Defaults:

- Transport: stdio.
- MCP surface: `public` for coding agents.
- No remote HTTP listener is started by default.
- No API token is required for the local stdio process.
- Do not enable the broader `all` or legacy tool surface by default.

### 4.5 Skill installation

Install the selected Skill resources to the agent-discovered locations:

- Codex user scope: `$HOME/.agents/skills/aekb-engineering/`.
- Codex/Antigravity project scope: `<project>/.agents/skills/aekb-engineering/`.
- Antigravity user scope: use its currently documented global Skill directory, verified at implementation time.

The optional `aekb-knowledge-maintainer` Skill must be separately selected and should not be installed by default for ordinary application coding.

### 4.6 Knowledge data and model setup

Do not bundle proprietary books, private indexes, user documents, databases, or model weights in the installer or public package.

After installation:

- Initialize a clean local runtime directory.
- Explain that a fresh install may have no search index and may report `not_ready` or `degraded`.
- Provide an explicit, rights-aware Knowledge Pack installation/verification flow.
- Explain the optional `BAAI/bge-small-en-v1.5` ONNX model cache needed for dense V3.7 retrieval.
- Keep BM25/SQLite fallback behavior clear.
- Never download or redistribute books or corpora without valid rights metadata and user consent.

## 5. One-command installation experience

Target user experience (illustrative only; do not publish until implemented and tested):

```powershell
irm https://raw.githubusercontent.com/Kyrollo/AEKB/main/install.ps1 | iex
```

The installer should:

1. Display the AEKB version, license, selected agents, and exact changes before applying them.
2. Check supported Python version and required OS tooling.
3. Create or update the isolated runtime environment.
4. Install the pinned AEKB release Wheel.
5. Install bundled Skill resources.
6. Configure Codex and/or Antigravity MCP entries in the selected scope.
7. Run `pip check`, AEKB diagnostics, MCP stdio handshake, and Skill validation.
8. Print restart/reload instructions for each selected agent.
9. Print status, update, repair, and uninstall commands.

Requirements for macOS/Linux:

- Provide a matching signed/checksummed shell installer.
- Do not use shell commands that pipe remote scripts to execution without first showing integrity and trust information; provide a checksum-verifiable download path.

The example PowerShell command above is a future target, not a working installer in the current release.

## 6. Update, rollback, and uninstall lifecycle

- `update` downloads a specific released version, validates its checksum, installs atomically, and preserves user data/configuration.
- `rollback` can restore the previous runtime version without deleting the user's indexes or models.
- `status` reports runtime version, Skill files, MCP configuration, and selected scope.
- `doctor` verifies Python executable, MCP stdio startup, tool discovery, data paths, index readiness, and Skill validity.
- `uninstall` removes only AEKB-managed Skill folders and MCP entries; preserves unrelated config, all user data, indexes, books, models, logs, and backups unless separately requested.
- Maintain an installation manifest with installed version, files managed, hashes, agent targets, and config backups.

## 7. Security, privacy, and licensing requirements

- Preserve Apache-2.0 attribution and license files for project-owned AEKB material.
- Preserve third-party license notices; do not relicense third-party components.
- Never send user books, private indexes, retrieved evidence, credentials, or telemetry to a hosted service by default.
- No secrets in MCP JSON/TOML configuration unless the user explicitly configures a needed external service; prefer environment-variable references where supported.
- Validate installer downloads with SHA-256 and, where supported, signed release metadata.
- Keep local MCP stdio as the default. Remote exposure requires explicit configuration, strong authentication, TLS/HSTS reverse proxy, and production security review.
- Do not imply that technical preview risk acceptance or security-review waiver applies to production deployments.

## 8. Implementation phases

### Phase 0 — Compatibility and packaging audit

- Verify latest Codex and Antigravity Skills/MCP paths and schemas.
- Identify mismatches in existing `ADAPTER_SPECS` and docs (especially Antigravity MCP config path).
- Audit current Wheel/Sdist contents and Skill dependencies.
- Freeze the installer contract and supported agent version matrix.

**Exit criteria:** Written compatibility matrix, confirmed install roots, and a tested resource packaging design.

### Phase 1 — Wheel-bundled Skills and runtime layout

- Package both Skills and all referenced resources.
- Add deterministic resource discovery from installed Wheel.
- Define per-OS runtime/data directory mapping.
- Test Wheel and Sdist installations in clean environments with no source checkout.

**Exit criteria:** Installed package can find and validate all distributable Skill resources without Git or a source directory.

### Phase 2 — Cross-agent configuration engine

- Implement Codex TOML merge and Antigravity JSON merge against current official schemas.
- Add project/user scopes and explicit dry-run previews.
- Preserve unrelated settings and create recoverable backups.
- Add migration handling for legacy AEKB config paths.

**Exit criteria:** Repeated installs are idempotent; updates and uninstalls change only AEKB-managed config.

### Phase 3 — Unified CLI and installers

- Implement `aekb agent install/status/doctor/update/uninstall`.
- Add Windows PowerShell installer and POSIX installer.
- Add version pinning, checksum verification, rollback, and useful diagnostics.

**Exit criteria:** New users can install AEKB runtime + selected Skill + MCP without cloning the repository.

### Phase 4 — Integration and compatibility testing

- Test on clean Windows 11, Ubuntu, and macOS environments where supported.
- Test Codex CLI/IDE MCP discovery and Skill invocation.
- Test Antigravity IDE/CLI MCP discovery and Skill invocation.
- Test MCP startup timeouts, restart behavior, Unicode paths, spaces in paths, and malformed pre-existing configs.
- Verify all MCP tools on the `public` surface and no unintended tools on default configuration.
- Verify uninstall leaves unrelated agent configuration and all user data intact.

**Exit criteria:** Automated tests pass and each listed agent has real end-to-end invocation evidence, not config-only evidence.

### Phase 5 — Release and documentation

- Publish updated Wheel/Sdist and checksum manifest.
- Publish versioned installer scripts and verify their checksums.
- Update README, Quickstart, Agent Setup, Troubleshooting, and release notes.
- Add short install examples for Codex and Antigravity.
- Document the exact difference between package installation, Skill installation, MCP connection, and local knowledge/index readiness.

**Exit criteria:** Release assets, docs, checksums, and live install verification all refer to the same release commit and version.

## 9. Acceptance criteria for the future release

A release is ready only when all of the following are true:

- No Git clone or full source download is required for supported install flows.
- One guided install operation installs the selected runtime, Skills, and MCP registrations.
- Codex and Antigravity global and project scopes work as documented.
- The installer does not overwrite unrelated user settings or MCP servers.
- MCP stdio handshake and tool discovery pass on real supported agent versions.
- Skills are discoverable and successfully invoked by each claimed supported agent.
- Clean install, update, rollback, and uninstall tests pass.
- Wheel and Sdist contain the required Skill resources and Apache-2.0 metadata.
- SHA-256 checksums verify all public install artifacts.
- No private books, indexes, databases, model weights, or credentials are included.
- All known limitations and preview security notices remain visible.

## 10. Decisions still required

- Confirm whether first-party install should default to **user/global** scope or ask the user each time.
- Confirm whether `aekb-knowledge-maintainer` is an optional component or a separate install profile.
- Confirm the exact installer distribution channel and whether a Vercel `skills` CLI integration should be offered as an alternative.
- Confirm the final release version after implementation and compatibility validation.

## 11. Current manual installation references

Until this roadmap is implemented, users can:

- Install the runtime Wheel from the published GitHub Release.
- Install `aekb-engineering` through the `skills` CLI from the public repository.
- Configure the local stdio MCP server separately for Codex and Antigravity.

See:

- <https://github.com/Kyrollo/AEKB/releases/tag/v0.1.0-preview.1>
- <https://github.com/Kyrollo/AEKB/blob/main/docs/product/AGENT_SETUP.md>
- <https://learn.chatgpt.com/docs/build-skills>
- <https://learn.chatgpt.com/docs/extend/mcp>
- <https://antigravity.google/docs/mcp/>

---

**Owner note:** This roadmap is a planning document only. It does not change the published `v0.1.0-preview.1` release and does not authorize implementation, commits, or release publication by itself.
