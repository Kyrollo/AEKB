# Unified AEKB Skill (`aekb-engineering`)

**Author / Maintainer:** [Kerollos Mansour](https://github.com/Kyrollo)  
**Location:** `skills/aekb-engineering/`

All AEKB Agent Skill capabilities are consolidated into a **single unified Skill**: [`skills/aekb-engineering/SKILL.md`](../../skills/aekb-engineering/SKILL.md).

## Old-to-New Skill Consolidation Mapping

| Previous Skill | Previous Role | New Unified Location |
| :--- | :--- | :--- |
| `skills/aekb-engineering/` | Engineering evidence retrieval, `EvidenceBundle` contracts, domain checklists, CLI fallback (`scripts/query_aekb.py`) | `skills/aekb-engineering/SKILL.md` + `references/{architecture-and-adrs,database-and-migrations,api-and-contracts,security-and-privacy,testing-and-regression,debugging-and-remediation,cloud-devops-sre,ai-and-rag-systems}.md` + `scripts/query_aekb.py` |
| `skills/aekb-knowledge-maintainer/` | Corpus onboarding, rights/SSRF gates, Knowledge Pack lifecycle (`core`/`standard`/`full`), index health & fallback | Merged into `skills/aekb-engineering/SKILL.md` ("Knowledge Maintenance, Packs & Index Operations") + `skills/aekb-engineering/references/ingestion-and-rights.md` + `skills/aekb-engineering/references/packs-and-index-operations.md` |

## Validation

Validated with `aekb.skills.validator.validate_skills_directory(Path("skills"))`:
- `valid: true`, `skills_count: 1`, `validated: ["aekb-engineering"]`, `0` errors, `10` progressive-disclosure reference links verified, `0` non-portable host paths.
