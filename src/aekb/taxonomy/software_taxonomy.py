"""Software-focused 17-category taxonomy (A-Q), cross-cutting dimensions, and word-boundary scope classifier."""

from __future__ import annotations

import re
from dataclasses import dataclass
from aekb.domain.models import CorpusScopeClass


@dataclass(frozen=True)
class TaxonomyCategory:
    code: str
    name: str
    keywords: tuple[str, ...]
    recommended_skills: tuple[str, ...]


CATEGORIES: tuple[TaxonomyCategory, ...] = (
    TaxonomyCategory(
        "A",
        "Computer Science Foundations",
        ("algorithm", "data structure", "computational complexity", "discrete mathematics", "automata", "computability", "operating system", "concurrency", "computer network", "computer architecture", "compiler", "interpreter", "distributed computing", "unix", "xv6", "riscv", "linear algebra", "bayesian", "information theory", "quantum computing", "qiskit"),
        ("aekb-software-engineering", "aekb-system-architecture"),
    ),
    TaxonomyCategory(
        "B",
        "Programming Languages and Programming Practice",
        ("python", "java", "c++", "javascript", "typescript", "golang", "rust", "c#", "dotnet", "php", "ruby", "kotlin", "swift", "functional programming", "shell scripting", "linux command line", "bash", "memory model"),
        ("aekb-software-engineering",),
    ),
    TaxonomyCategory(
        "C",
        "Software Engineering and Code Quality",
        ("clean code", "solid", "design pattern", "anti-pattern", "refactoring", "modularity", "code review", "technical debt", "maintainability", "software design", "research software engineering", "google engineering practices"),
        ("aekb-software-engineering", "aekb-debugging-remediation"),
    ),
    TaxonomyCategory(
        "D",
        "Software and Solution Architecture / System Design",
        ("system design", "solution architecture", "domain-driven design", "modular monolith", "microservices", "event-driven", "distributed systems", "cqrs", "event sourcing", "hexagonal", "clean architecture", "c4 model", "architecture decision record", "api gateway", "raft", "paxos", "500 lines"),
        ("aekb-system-architecture",),
    ),
    TaxonomyCategory(
        "E",
        "Database Engineering and Data Stores",
        ("database", "sql", "postgresql", "mysql", "sqlite", "sql server", "b-tree", "lsm", "mvcc", "query optimization", "transaction isolation", "sharding", "replication", "nosql", "redis", "mongodb", "schema migration"),
        ("aekb-database-engineering",),
    ),
    TaxonomyCategory(
        "F",
        "Backend, API, and Integration Engineering",
        ("backend", "rest api", "graphql", "grpc", "openapi", "oauth", "oidc", "jwt", "background job", "task queue", "webhook", "rate limiting", "idempotency", "fastapi", "nestjs"),
        ("aekb-api-integration-contracts", "aekb-software-engineering"),
    ),
    TaxonomyCategory(
        "G",
        "Frontend and Full-Stack Engineering",
        ("frontend", "html", "css", "react", "next.js", "vite", "component architecture", "state management", "accessibility", "wcag", "browser api", "design system", "full-stack"),
        ("aekb-software-engineering", "aekb-api-integration-contracts"),
    ),
    TaxonomyCategory(
        "H",
        "Artificial Intelligence and Machine Learning",
        ("machine learning", "deep learning", "neural network", "transformer", "attention", "pytorch", "scikit-learn", "natural language processing", "computer vision", "mlops", "neurosymbolic", "scientific computing", "numpy", "scipy", "sympy", "matplotlib"),
        ("aekb-ai-agentic-knowledge",),
    ),
    TaxonomyCategory(
        "I",
        "Agentic AI and LLM Engineering",
        ("llm", "large language model", "agentic", "prompt engineering", "context engineering", "tool use", "function calling", "multi-agent", "model context protocol", "guardrails", "langgraph"),
        ("aekb-ai-agentic-knowledge",),
    ),
    TaxonomyCategory(
        "J",
        "RAG, Search, and Knowledge Systems",
        ("retrieval-augmented", "bm25", "semantic search", "vector database", "reranking", "chunking", "knowledge graph", "graphrag", "provenance", "fts5"),
        ("aekb-ai-agentic-knowledge",),
    ),
    TaxonomyCategory(
        "K",
        "Cybersecurity and Privacy Engineering",
        ("cybersecurity", "application security", "threat model", "stride", "owasp", "asvs", "iam", "rbac", "authorization", "authentication", "oauth", "jwt", "cryptography", "pentest", "supply chain security", "secrets management", "tenant isolation", "privacy engineering"),
        ("aekb-appsec-privacy",),
    ),
    TaxonomyCategory(
        "L",
        "Cloud, DevOps, Platform Engineering, and Infrastructure",
        ("devops", "docker", "container", "kubernetes", "cncf", "ci/cd", "terraform", "infrastructure as code", "platform engineering", "finops", "cloud native"),
        ("aekb-cloud-devops-sre",),
    ),
    TaxonomyCategory(
        "M",
        "Software Testing and Quality Engineering",
        ("software testing", "unit test", "integration test", "contract test", "end-to-end", "playwright", "pytest", "regression testing", "tdd", "bdd", "fuzzing", "mutation testing", "quality engineering"),
        ("aekb-testing-regression",),
    ),
    TaxonomyCategory(
        "N",
        "SRE, Production Engineering, and Observability",
        ("site reliability", "sre", "slo", "error budget", "opentelemetry", "distributed tracing", "observability", "incident management", "postmortem", "disaster recovery", "runbook"),
        ("aekb-cloud-devops-sre",),
    ),
    TaxonomyCategory(
        "O",
        "Data Engineering and Analytics Infrastructure",
        ("data engineering", "etl", "elt", "data warehouse", "lakehouse", "kafka", "spark", "data pipeline", "data governance", "reproducibility", "turing way", "foundation of data science"),
        ("aekb-database-engineering",),
    ),
    TaxonomyCategory(
        "P",
        "Product Engineering and SaaS Systems",
        ("saas", "multi-tenant", "multi-tenancy", "entitlement", "subscription", "billing", "metering", "rbac", "audit trail", "feature flag", "product requirements"),
        ("aekb-production-product", "aekb-requirements-planning"),
    ),
    TaxonomyCategory(
        "Q",
        "Engineering Leadership and Team Practices",
        ("engineering leadership", "engineering management", "team topology", "technical leadership", "code review culture", "developer productivity"),
        ("aekb-engineering-orchestration", "aekb-requirements-planning"),
    ),
)

DIMENSIONS: tuple[str, ...] = (
    "foundational_theory",
    "design_and_architecture",
    "practical_implementation",
    "testing_and_verification",
    "production_operations",
    "research_and_emerging_methods",
    "case_studies_and_lessons_learned",
    "security_and_privacy",
    "performance_and_scalability",
    "cost_and_operational_complexity",
)

_STRONG_SW_PATTERNS: tuple[str, ...] = (
    r"\bsoftware\b", r"\bprogramming\b", r"\bpython\b", r"\brust\b", r"\bjavascript\b",
    r"\btypescript\b", r"\bgolang\b", r"\bjava\b", r"\bcompiler\b", r"\bcompilers\b",
    r"\bdatabase\b", r"\bdatabases\b", r"\bpostgresql\b", r"\bsql\b", r"\boperating systems?\b",
    r"\bxv6\b", r"\bcomputer networks?\b", r"\balgorithms?\b", r"\bdata structures?\b",
    r"\bdistributed systems?\b", r"\bsystem design\b", r"\bdata-intensive\b",
    r"\bmicroservices\b", r"\bsoftware architecture\b", r"\bclean code\b",
    r"\bdiscrete mathematics\b", r"\bdeep learning\b", r"\bmachine learning\b",
    r"\bneurosymbolic\b", r"\breliable ai\b", r"\bdata science\b", r"\bdata engineering\b",
    r"\bcryptography\b", r"\bowasp\b", r"\bcybersecurity\b", r"\bcncf\b",
    r"\bkubernetes\b", r"\bdocker\b", r"\bdevops\b",
    r"\bopentelemetry\b", r"\bsre\b", r"\bfuzzing\b", r"\bqiskit\b", r"\bquantum computing\b",
    r"\bnumpy\b", r"\bscipy\b", r"\bsympy\b", r"\bmatplotlib\b", r"\bturing way\b",
    r"\bgoogle engineering practices\b", r"\b500 lines or less\b",
)

_ADJACENT_COMPUTING_PATTERNS: tuple[str, ...] = (
    r"\bembedded\b", r"\bpythonrobotics\b", r"\brobotics\b", r"\bslam\b", r"\bros\s*2\b",
    r"\bdigital signal processing\b", r"\bsignal processing\b", r"\bthink bayes\b",
    r"\bthink dsp\b", r"\blinear algebra\b", r"\bscientific computing\b",
    r"\bcalculus \(volumes 1, 2, and 3\)",
    r"\bvlsi design\b", r"\bfault-tolerant control\b", r"\bcontrol systems\b",
    r"\bmodel predictive control\b", r"\bautonomous vehicles\b",
)

_MIXED_BIOMED_PATTERNS: tuple[str, ...] = (
    r"\bbioinformatics\b", r"\bpharmaceutical\b", r"\bmedicine\b", r"\bclinical\b",
    r"\bendodontics\b", r"\bspinal\b", r"\bdiabetes\b", r"\bvirology\b",
    r"\bbiosensors\b", r"\bglobal health\b", r"\bprotein chirality\b", r"\bbiomedical\b",
)

_HARD_OUT_OF_SCOPE_PATTERNS: tuple[str, ...] = (
    r"\buniversity physics\b", r"\bannals of scientific society for assembly\b",
    r"\binformation discrete mathematics\b",
    r"\bcalculus\b", r"\belectrodynamics\b", r"\bquantum theory\b",
    r"\bspacetime\b", r"\brelativity\b", r"\bphotons\b", r"\belectromagnetic\b",
    r"\bchemistry\b", r"\bchemical biology\b", r"\bchemical technology\b", r"\bvirology\b",
    r"\bagroecology\b", r"\bbiodiversity\b", r"\bred list of bees\b", r"\bendodontics\b",
    r"\bspinal disorders\b", r"\bveterinary\b", r"\bdiabetes\b", r"\baneurysms\b",
    r"\bcapillary refill\b", r"\btissue mechanics\b", r"\breinforced concrete\b",
    r"\bmechanical engineering\b", r"\bfluid dynamic\b", r"\bwind tunnel\b",
    r"\bflight testing\b", r"\bmetallurgical\b", r"\bsuperlattices\b",
    r"\bcrystalline materials\b", r"\bwaste batteries\b", r"\bco2 capture\b",
    r"\brenewable energy\b", r"\bcritical minerals\b", r"\bplastic pollution\b",
    r"\bwater futures\b", r"\bboarding schools\b", r"\beducation policy\b",
    r"\bshaping education\b", r"\beducational opportunity\b", r"\buniversal health coverage\b",
    r"\beconomics\b", r"\bfinance\b", r"\bmacroeconomics\b", r"\bmicroeconomics\b",
    r"\bpoverty\b", r"\bpsychology\b", r"\borganizational behavior\b", r"\bgig work\b",
    r"\bhate speech\b", r"\beq-5d\b", r"\bvalue chain\b", r"\bindustrial ecology\b",
    r"\btourism\b", r"\bagriculture\b", r"\bbiography of\b", r"\bescape philosophy\b",
    r"\bgambling blindfolded\b", r"\bzebts\b", r"\bzero-entropy topological\b",
    r"\blaw of unity of being\b", r"\bsubstrate theory\b", r"\bcausal ethics\b",
    r"\bcase of california\b", r"\bgreat mindshift\b", r"\binterdisciplinarity\b",
    r"\bhumanistic wellbeing\b", r"\brailway rolling stock\b", r"\bpharmacometric\b",
    r"\bserpentinization\b", r"\bmuscle coactivation\b", r"\bmachine-building\b",
    r"\bmaterial management\b", r"\bnarrative systems\b", r"\bvisual algorithm\b",
    r"\bcognitive control\b", r"\bself-evolving legislation\b", r"\bcybernetic law\b",
    r"\bsocial protection\b", r"\bblack holes\b", r"\bginibre ensembles\b",
    r"\bfunctional analysis\b", r"\bdifferential equations\b", r"\bmultivariable calculus\b",
    r"\bcosmology\b", r"\bhigh-pressure workshop\b", r"\bnanoelectronics\b",
    r"\belectronic devices\b", r"\belectrothermal\b", r"\bpredistortion\b",
    r"\bvibrating systems\b", r"\bindustrial process automation\b", r"\bprocess technology\b",
    r"\bconservation element\b", r"\boperator.?spectral\b", r"\bmathematical theory of secrecy\b",
    r"\bmechanisms in medicine\b", r"\boperation research\b", r"\bmanagement talks\b",
    r"\bunified loop dynamics\b", r"\binstantaneolus\b", r"\bglobal health\b",
    r"\bresearch in chemical\b", r"\bprotein chirality\b",
)


def _has_word(text: str, pat: str) -> bool:
    return bool(re.search(pat, text, re.IGNORECASE))


def map_categories(text: str) -> list[str]:
    low = (text or "").lower()
    matched: list[str] = []
    for cat in CATEGORIES:
        if any(re.search(rf"\b{re.escape(kw)}\b", low) for kw in cat.keywords):
            matched.append(cat.code)
    return matched


def classify_text_scope(
    title: str, domain: str = "", content_sample: str = ""
) -> tuple[CorpusScopeClass, str, list[str]]:
    """Classify a book by title, metadata, and content into the 4 normative scope classes."""
    title_str = title or ""
    domain_str = domain or ""
    combined = f"{title_str}\n{domain_str}\n{content_sample}"
    cats = map_categories(combined)

    # 1. Computing-adjacent explicit math/computing checks before generic exclusions
    if _has_word(title_str, r"\bcalculus \(volumes 1, 2, and 3\)"):
        return CorpusScopeClass.COMPUTING_ADJACENT, "Foundational calculus mathematics used in AI optimization, gradients, and scientific computing", cats or ["A"]

    if _has_word(title_str, r"\binformation discrete mathematics\b"):
        return CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW, "Self-published mathematical treatise quarantined for human review", cats

    # 2. Explicit hard out-of-scope check against title/domain
    for pat in _HARD_OUT_OF_SCOPE_PATTERNS:
        if _has_word(title_str, pat):
            return CorpusScopeClass.OUT_OF_SCOPE, f"Out-of-scope non-computing subject ({pat.strip(chr(92) + 'b')})", []

    # 2. Mixed computing + biomedical/health/chemistry -> quarantine for review (never auto-delete)
    if any(_has_word(title_str, p) for p in _MIXED_BIOMED_PATTERNS) and (
        any(_has_word(title_str, p) for p in _STRONG_SW_PATTERNS)
        or any(_has_word(title_str, p) for p in _ADJACENT_COMPUTING_PATTERNS)
    ):
        return CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW, "Mixed computing and biomedical/clinical subject requires human review", cats

    # 3. Clear software/CS/AI/DB/Security/DevOps primary works
    title_and_domain = f"{title_str}\n{domain_str}"
    if any(_has_word(title_and_domain, p) for p in _STRONG_SW_PATTERNS):
        if any(_has_word(title_and_domain, p) for p in (r"\bnumpy\b", r"\bscipy\b", r"\bsympy\b", r"\bmatplotlib\b", r"\bembedded\b", r"\brobotics\b", r"\bdsp\b")):
            return CorpusScopeClass.COMPUTING_ADJACENT, "Computing/AI-relevant scientific library or embedded software", cats or ["H"]
        return CorpusScopeClass.SOFTWARE_PRIMARY, "Directly within CS, software engineering, architecture, DB, security, AI, or DevOps scope", cats or ["C"]

    # 4. Computing-adjacent (embedded, robotics software, numerical/signal computing, ML math)
    if any(_has_word(title_str, p) for p in _ADJACENT_COMPUTING_PATTERNS):
        if any(bad in domain_str.lower() for bad in ("mechanical", "chemical", "civil")):
            return CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW, "Adjacent control/robotics title with traditional engineering metadata", cats
        return CorpusScopeClass.COMPUTING_ADJACENT, "Computing-adjacent embedded, robotics software, signal/numerical computing, or ML math", cats or ["A"]

    # 5. Borderline/ambiguous items (e.g. Responsible AI policy, general Statistics, Computational treatises)
    if any(_has_word(title_str, p) for p in (r"\bresponsible ai\b", r"\bstatistics\b", r"\bdiscrete mathematics\b", r"\bcomputational\b", r"\bapplied mathematics\b")):
        return CorpusScopeClass.AMBIGUOUS_REQUIRES_REVIEW, "Borderline policy/math/treated-computing title quarantined for human review", cats

    return CorpusScopeClass.OUT_OF_SCOPE, "Non-computing general science, humanities, or unrelated engineering domain", []
