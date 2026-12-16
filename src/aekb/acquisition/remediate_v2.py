"""Complete v2 catalog, bibliographic provenance, equivalence, docs DB, and KG remediation engine."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from aekb.acquisition.catalog_parser import write_manifest
from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import (
    KnowledgeRelationship,
    RelationshipType,
    SemanticRelationClass,
    utc_now_iso,
)

# Ground-truth bibliographic metadata verified directly from downloaded PDF title pages / ZIP LICENSE & README files.
# Never copied from target catalog entries.
ACTUAL_ASSET_BIBLIOGRAPHIC_METADATA: dict[str, dict[str, str]] = {
    "ASSET-001": {
        "title": "Algorithms",
        "authors": "Jeff Erickson",
        "edition": "0th/Pre-Publication Draft (Dec 30, 2018)",
        "license": "CC-BY-4.0",
    },
    "ASSET-002": {
        "title": "Open Data Structures (in C++)",
        "authors": "Pat Morin",
        "edition": "Edition 0.1G-beta",
        "license": "CC-BY-2.5-CA",
    },
    "ASSET-003": {
        "title": "Mathematics for Computer Science",
        "authors": "Eric Lehman, F. Thomson Leighton, Albert R. Meyer",
        "edition": "2018 Revised Edition",
        "license": "CC-BY-SA-4.0",
    },
    "ASSET-004": {
        "title": "Competitive Programmer's Handbook",
        "authors": "Antti Laaksonen",
        "edition": "Draft July 3, 2018",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-005": {
        "title": "Programming Languages: Application and Interpretation",
        "authors": "Shriram Krishnamurthi",
        "edition": "Brown University Online Edition",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-006": {
        "title": "The Open Logic Text",
        "authors": "Open Logic Project",
        "edition": "Revision 17052d6",
        "license": "CC-BY-4.0",
    },
    "ASSET-007": {
        "title": "Think Complexity",
        "authors": "Allen B. Downey",
        "edition": "Version 2.6.4",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-008": {
        "title": "Computer Science from the Bottom Up",
        "authors": "Ian Wienand",
        "edition": "Open Online Edition",
        "license": "CC-BY-SA-3.0",
    },
    "ASSET-009": {
        "title": "An Introduction to Computer Networks",
        "authors": "Peter L. Dordal",
        "edition": "Release 2.0.11 (Jul 20, 2023)",
        "license": "CC-BY-NC-ND-4.0",
    },
    "ASSET-010": {
        "title": "Theory of Computation: Making Connections",
        "authors": "Jim Hefferon",
        "edition": "Second Edition",
        "license": "CC-BY-SA-4.0 / GFDL",
    },
    "ASSET-011": {
        "title": "Information Theory, Inference, and Learning Algorithms",
        "authors": "David J. C. MacKay",
        "edition": "Cambridge University Press 2003 (Free Online PDF)",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-012": {
        "title": "Think Python: How to Think Like a Computer Scientist",
        "authors": "Allen B. Downey",
        "edition": "2nd Edition, Version 2.4.1",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-013": {
        "title": "Think Java: How to Think Like a Computer Scientist",
        "authors": "Allen B. Downey, Chris Mayfield",
        "edition": "2nd Edition, Version 7.1.1",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-014": {
        "title": "Think Data Structures",
        "authors": "Allen B. Downey",
        "edition": "Version 1.1.0",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-015": {
        "title": "Think OS: A Brief Introduction to Operating Systems",
        "authors": "Allen B. Downey",
        "edition": "Version 0.7.4",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-016": {
        "title": "Python for Everybody: Exploring Data in Python 3",
        "authors": "Charles R. Severance",
        "edition": "Open Textbook Edition",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-017": {
        "title": "Eloquent JavaScript",
        "authors": "Marijn Haverbeke",
        "edition": "4th Edition (2024)",
        "license": "CC-BY-NC-3.0",
    },
    "ASSET-018": {
        "title": "You Don't Know JS Yet (book series)",
        "authors": "Kyle Simpson",
        "edition": "2nd Edition",
        "license": "CC-BY-NC-ND-4.0 (LICENSE.txt)",
    },
    "ASSET-019": {
        "title": "The Rust Programming Language",
        "authors": "Steve Klabnik, Carol Nichols, Rust Community",
        "edition": "Upstream Rust Book",
        "license": "MIT / Apache-2.0",
    },
    "ASSET-020": {
        "title": "Crafting Interpreters",
        "authors": "Robert Nystrom",
        "edition": "Upstream Repository Edition",
        "license": "MIT (LICENSE)",
    },
    "ASSET-021": {
        "title": "Learn You a Haskell for Great Good!",
        "authors": "Miran Lipovaca",
        "edition": "Open Web Edition",
        "license": "CC-BY-NC-SA-3.0",
    },
    "ASSET-022": {
        "title": "Pro Git",
        "authors": "Scott Chacon, Ben Straub",
        "edition": "Second Edition",
        "license": "CC-BY-NC-SA-3.0 (LICENSE.asc)",
    },
    "ASSET-023": {
        "title": "Lua 5.4 Reference Manual",
        "authors": "Roberto Ierusalimschy, Luiz Henrique de Figueiredo, Waldemar Celes",
        "edition": "Lua 5.4",
        "license": "MIT",
    },
    "ASSET-024": {
        "title": "Go 101",
        "authors": "Tapir Liu / Go 101 Contributors",
        "edition": "Upstream Repository Edition (go101.org)",
        "license": "CC-BY-4.0 / Repo LICENSE",
    },
    "ASSET-025": {
        "title": "Beej's Guide to C Programming",
        "authors": "Brian \"Beej Jorgensen\" Hall",
        "edition": "Version 1.1.0",
        "license": "CC-BY-NC-ND-3.0",
    },
    "ASSET-026": {
        "title": "Introduction to Compilers and Language Design",
        "authors": "Prof. Douglas Thain",
        "edition": "Second Edition",
        "license": "CC-BY-NC-ND-4.0",
    },
    "ASSET-029": {
        "title": "The Architecture of Open Source Applications (Vol 1 & Vol 2 Repository)",
        "authors": "Amy Brown, Greg Wilson (eds.), AOSA Contributors",
        "edition": "aosabook/aosabook (src/v1 & src/v2)",
        "license": "CC-BY-3.0 (LICENSE.md)",
    },
    "ASSET-032": {
        "title": "Distributed Systems: for fun and profit",
        "authors": "Mikito Takada",
        "edition": "Open Book (mixu/distsysbook)",
        "license": "MIT / Repo LICENSE",
    },
    "ASSET-037": {
        "title": "Django Girls Tutorial",
        "authors": "Django Girls Contributors",
        "edition": "Upstream Repository Edition (DjangoGirls/tutorial)",
        "license": "CC-BY-SA-4.0 (LICENSE)",
    },
    "ASSET-038": {
        "title": "RESTful Web Services",
        "authors": "Leonard Richardson, Sam Ruby",
        "edition": "2007 Edition (Free Author PDF)",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-041": {
        "title": "RFC 9700: Best Current Practice for OAuth 2.0 Security",
        "authors": "Torsten Lodderstedt, John Bradley, Andres Labunsky, Daniel Fett",
        "edition": "IETF RFC 9700",
        "license": "IETF Trust License",
    },
    "ASSET-046": {
        "title": "Dive into Deep Learning",
        "authors": "Aston Zhang, Zachary C. Lipton, Mu Li, Alexander J. Smola",
        "edition": "Second Edition",
        "license": "CC-BY-SA-4.0",
    },
    "ASSET-054": {
        "title": "Computer Vision: Algorithms and Applications",
        "authors": "Richard Szeliski",
        "edition": "1st Edition (September 3, 2010 Draft)",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-056": {
        "title": "Artificial Intelligence Technology",
        "authors": "Huawei Technologies Co., Ltd.",
        "edition": "1st Edition (Springer Open Access)",
        "license": "CC-BY-NC-ND-4.0",
    },
    "ASSET-068": {
        "title": "The Linux Command Line",
        "authors": "William Shotts",
        "edition": "Seventh Internet Edition (25.12A)",
        "license": "CC-BY-NC-ND-3.0",
    },
    "ASSET-069": {
        "title": "Test Automation Guide",
        "authors": "Joel Parker Henderson (ed.)",
        "edition": "Version 1.0.0",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-074": {
        "title": "Strategic Product Management",
        "authors": "Frank Lemser",
        "edition": "Open Product Management Workflow",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
    "ASSET-075": {
        "title": "Technical Product Management",
        "authors": "Frank Lemser",
        "edition": "Open Product Management Workflow",
        "license": "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
    },
}

# Stage C strict equivalence re-evaluation:
# Downgraded to RELATED_RESOURCE_ONLY: CS-005, AR-010, AR-011, DB-003, AI-015, KG-008
DOWNGRADED_TO_RELATED: dict[str, tuple[str, list[str], list[str]]] = {
    "CS-005": (
        "PLAI (Krishnamurthi) shares functional/interpreter pedagogy with HtDP but uses a distinct curriculum and omits DrRacket/universe systematic design recipes; downgraded conservatively to RELATED_RESOURCE_ONLY.",
        ["Recursion", "Interpreters", "Type systems"],
        ["HtDP systematic design recipes", "DrRacket image/universe curriculum"],
    ),
    "AR-010": (
        "Architecture Patterns with Python covers tactical Python patterns (Repository, UoW, Events) but is not a comprehensive substitute for Eric Evans's strategic/ubiquitous-language DDD text; downgraded to RELATED_RESOURCE_ONLY.",
        ["Aggregates", "Repositories", "Domain Events", "Unit of Work"],
        ["Strategic DDD context mapping", "Distillation & large-scale structure"],
    ),
    "AR-011": (
        "Architecture Patterns with Python focuses on Pythonic event-driven patterns rather than Vernon's JVM/actor-model tactical and strategic DDD blueprint; downgraded to RELATED_RESOURCE_ONLY.",
        ["Tactical aggregates", "Domain Events"],
        ["Vernon strategic bounded-context integration", "Actor-model / JVM DDD patterns"],
    ),
    "DB-003": (
        "Watt & Eng's Database Design 2e covers general relational modeling and SQL, whereas Hernandez's Database Design for Mere Mortals is a methodology-driven design workbook; downgraded to RELATED_RESOURCE_ONLY.",
        ["Relational tables", "Normalization", "SQL basics"],
        ["Hernandez step-by-step interview/business-rule methodology"],
    ),
    "AI-015": (
        "Huawei/Springer Artificial Intelligence Technology (298 pages) is an introductory AI overview, not an equivalent substitute for Russell & Norvig's 1,100-page AIMA 4e reference; downgraded to RELATED_RESOURCE_ONLY.",
        ["Introductory search", "Knowledge representation", "Machine learning overview"],
        ["AIMA adversarial search", "CSP", "Probabilistic reasoning & POMDPs", "Robotics & NLP depth"],
    ),
    "KG-008": (
        "Introduction to Information Retrieval (2008) covers classical inverted-index IR, not modern vector-search / dense-embedding / hybrid AI search engine design; downgraded to RELATED_RESOURCE_ONLY.",
        ["Inverted indexes", "BM25/tf-idf", "IR evaluation"],
        ["Dense vector/ANN retrieval", "Hybrid neural-lexical search", "Modern vector DBs"],
    ),
    "AR-003": (
        "Physical asset ASSET-032 is Mikito Takada's 'Distributed Systems: for fun and profit', not van Steen & Tanenbaum's 'Distributed Systems, 4th Edition'; downgraded from EXACT_WORK to RELATED_RESOURCE_ONLY.",
        ["CAP theorem overview", "Replication & consistency basics", "Vector clocks"],
        ["van Steen & Tanenbaum 4e full distributed systems curriculum"],
    ),
}

# Rigorously verified 15 equivalents retained under Stage C
STRICT_VERIFIED_EQUIVALENT: dict[str, tuple[str, list[str], list[str], float]] = {
    "CS-010": (
        "Erickson's Algorithms covers recursion, backtracking, DP, greedy, graphs, shortest paths, max flow, and NP-hardness.",
        ["Dynamic programming", "Graph traversal", "Shortest paths", "MST", "Max flow", "NP-completeness"],
        ["Skiena war stories"],
        0.83,
    ),
    "CS-011": (
        "Erickson's Algorithms covers core CLRS algorithmic paradigms (divide-and-conquer, DP, greedy, amortized, graphs, flows, NP-completeness).",
        ["Divide and conquer", "Dynamic programming", "Greedy", "Graph algorithms", "Max flow", "NP-completeness"],
        ["Fibonacci heaps", "van Emde Boas trees"],
        0.82,
    ),
    "CS-013": (
        "Hefferon's Theory of Computation: Making Connections (2nd Ed) covers finite automata, regular languages, CFGs, Turing machines, decidability, and complexity.",
        ["Finite automata", "Regular languages", "Context-free grammars", "Turing machines", "Decidability", "Complexity"],
        ["Sipser-specific problem sets"],
        0.88,
    ),
    "CS-014": (
        "MIT Mathematics for Computer Science covers induction, proofs, number theory, graph theory, counting, recurrences, and discrete probability.",
        ["Proofs & induction", "Recurrences", "Asymptotics", "Number theory", "Counting", "Discrete probability"],
        ["Hypergeometric identities"],
        0.81,
    ),
    "PL-016": (
        "Go 101 (Tapir Liu) is a complete open Go textbook covering syntax, types, interfaces, goroutines/channels, memory model, and generics.",
        ["Go syntax & types", "Interfaces", "Goroutines & channels", "Memory model", "Generics"],
        ["Donovan & Kernighan exercises"],
        0.86,
    ),
    "PL-017": (
        "Beej's Guide to C Programming (v1.1.0) covers C syntax, pointers, memory management, structs, file I/O, preprocessor, and standard library.",
        ["C syntax", "Pointers & arrays", "Memory allocation", "Structs", "File I/O", "Preprocessor"],
        ["King university problem sets"],
        0.85,
    ),
    "PL-019": (
        "Thain's Introduction to Compilers and Language Design (2nd Ed) covers scanning, LL/LR parsing, ASTs, type checking, IR, and codegen.",
        ["Lexical scanning", "Parsing", "AST", "Type checking", "IR", "Code generation"],
        ["SSA advanced dataflow"],
        0.84,
    ),
    "PL-020": (
        "Thain's Introduction to Compilers and Language Design (2nd Ed) covers front-end and back-end compiler construction principles.",
        ["Lexical analysis", "Syntax analysis", "Semantic analysis", "Code generation", "Optimization"],
        ["Polyhedral loop parallelization"],
        0.82,
    ),
    "AR-012": (
        "Architecture Patterns with Python covers tactical domain modeling, bounded-context separation, aggregates, events, and CQRS.",
        ["Domain modeling", "Bounded contexts", "Aggregates", "Event-driven messaging", "CQRS"],
        ["Khononov heuristic decision trees"],
        0.81,
    ),
    "DB-002": (
        "Watt & Eng's Database Design (2nd Ed) covers relational modeling, ER diagrams, keys, normalization (1NF-BCNF), and SQL.",
        ["Relational model", "ER modeling", "Normalization", "SQL", "Integrity constraints"],
        ["Runestone interactive exercises"],
        0.87,
    ),
    "AI-005": (
        "Dive into Deep Learning (2nd Ed) covers linear/MLP, CNNs, RNNs, attention/transformers, optimization, and generative models.",
        ["Linear algebra & autodiff", "MLPs", "CNNs", "RNNs", "Transformers", "Optimization"],
        ["Measure-theoretic probability foundations"],
        0.85,
    ),
    "AI-016": (
        "Murphy's Probabilistic Machine Learning: An Introduction covers Bayesian inference, linear/kernel models, mixture models/EM, and graphical models.",
        ["Probability & Bayes", "Linear models", "Kernel methods", "Mixture models & EM", "Graphical models"],
        ["Bishop exercise solutions"],
        0.86,
    ),
    "KG-002": (
        "Manning/Raghavan/Schutze IIR covers inverted indexes, boolean/ranked retrieval, tf-idf, evaluation, classification, and web search.",
        ["Inverted indexes", "Boolean & vector space retrieval", "BM25/tf-idf", "IR evaluation", "Web search"],
        ["Galago C++ labs"],
        0.88,
    ),
    "KG-006": (
        "Introduction to Information Retrieval covers inverted index construction, compression, scoring, ranking, and evaluation metrics.",
        ["Index construction", "Index compression", "Ranked retrieval", "Evaluation"],
        ["Buttcher C++ benchmarks"],
        0.85,
    ),
    "KG-007": (
        "Introduction to Information Retrieval covers core IR models, indexing, querying, classification, clustering, and web link analysis.",
        ["IR models", "Indexing & compression", "Evaluation", "Text classification", "Web search"],
        ["Multimedia/cross-lingual IR"],
        0.84,
    ),
}

STRICT_SAME_WORK_EDITIONS: dict[str, tuple[str, str, list[str], list[str]]] = {
    "OPS-001": (
        "Seventh Internet Edition (25.12A)",
        "Verified directly from downloaded TLCL-25.12A.pdf title page: 'Seventh Internet Edition'.",
        ["Linux shell", "Navigation", "Permissions", "Processes", "Shell scripting", "Regex"],
        [],
    ),
    "PL-001": (
        "2nd Edition (Version 2.4.1)",
        "Official Green Tea Press 2nd Edition predecessor by Allen B. Downey.",
        ["Python basics", "Functions", "Recursion", "Data structures", "Files", "OOP"],
        ["3rd-edition Jupyter/LLM-assisted refactoring updates"],
    ),
    "BE-003": (
        "RESTful Web Services (2007 Edition)",
        "Official free author PDF by Leonard Richardson & Sam Ruby, predecessor to RESTful Web APIs.",
        ["REST architecture", "HTTP semantics", "URIs", "Representations", "Hypermedia"],
        ["2013 JSON-LD/HAL/Collection+JSON updates"],
    ),
    "SE-003": (
        "Volume 1 inside aosabook/aosabook (src/v1)",
        "Verified distinct Volume 1 directory (src/v1/epub/source/OEBPS/Text) inside official aosabook repository.",
        ["Asterisk", "Audacity", "Bash", "Berkeley DB", "CMake", "Git", "LLVM", "Python"],
        [],
    ),
    "AI-013": (
        "1st Edition (September 3, 2010 Draft)",
        "Verified directly from downloaded PDF copyright page: 'First Edition, September 3, 2010 draft'; target catalog requests 2nd Edition (2022).",
        ["Image formation", "Feature detection", "Structure from motion", "Dense stereo", "Recognition"],
        ["2nd Edition deep-learning vision updates (2010-2022)"],
    ),
}


def _ensure_v2_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS book_assets (
            asset_id TEXT PRIMARY KEY,
            canonical_asset_title TEXT NOT NULL,
            source_authors TEXT NOT NULL,
            source_edition TEXT NOT NULL,
            source_license TEXT NOT NULL,
            file_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            provenance_verified_at TEXT NOT NULL
        );
        """
    )
    existing_doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(docs_corpus_registry)").fetchall()}
    for col, col_def in (
        ("pages_skipped", "INTEGER NOT NULL DEFAULT 0"),
        ("excluded_license_changelog", "INTEGER NOT NULL DEFAULT 0"),
        ("excluded_oversized", "INTEGER NOT NULL DEFAULT 0"),
        ("excluded_boilerplate_stubs", "INTEGER NOT NULL DEFAULT 0"),
        ("failed_pages", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if col not in existing_doc_cols:
            conn.execute(f"ALTER TABLE docs_corpus_registry ADD COLUMN {col} {col_def}")
    conn.commit()


def run_remediation_v2(settings: AEKBSettings, manifest_path: Path) -> dict[str, Any]:
    """Execute complete v2 catalog provenance, equivalence, docs DB, and KG remediation."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw_books = manifest.get("books") or {}
    books: list[dict[str, Any]] = list(raw_books.values()) if isinstance(raw_books, dict) else list(raw_books)
    docs: list[dict[str, Any]] = manifest.get("docs_corpus") or []
    now = utc_now_iso()

    # Load existing evidence to preserve TOC outlines & file paths
    ev_path = settings.root_dir / "BOOK_EQUIVALENCE_EVIDENCE.json"
    old_ev_map: dict[str, dict[str, Any]] = {}
    if ev_path.exists():
        old_ev_data = json.loads(ev_path.read_text(encoding="utf-8"))
        for r in old_ev_data.get("records") or []:
            old_ev_map[r["book_id"]] = r

    # 1. Build clean asset-level provenance map from ACTUAL downloaded assets
    asset_map: dict[str, dict[str, str]] = {}
    for b in books:
        aid = b.get("asset_id") or ""
        if not aid or aid in asset_map:
            continue
        aid_short = "-".join(aid.split("-")[:2])
        meta = ACTUAL_ASSET_BIBLIOGRAPHIC_METADATA.get(aid) or ACTUAL_ASSET_BIBLIOGRAPHIC_METADATA.get(aid_short)
        if meta:
            asset_map[aid] = {
                "title": meta["title"],
                "authors": meta["authors"],
                "edition": meta["edition"],
                "license": meta["license"],
                "file_path": b.get("file_path") or "",
                "sha256": b.get("sha256") or "",
            }
        else:
            # For exact-work assets where canonical_asset_title was already verified
            lic = b.get("license_or_access_notes") or "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS"
            if not lic or lic.strip().lower() in ("unknown", ""):
                lic = "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS"
            asset_map[aid] = {
                "title": b.get("canonical_asset_title") or b.get("title") or "",
                "authors": b.get("authors") or "",
                "edition": b.get("edition") or "Current Verified Edition",
                "license": lic,
                "file_path": b.get("file_path") or "",
                "sha256": b.get("sha256") or "",
            }

    # 2. Re-evaluate every catalog book entry cleanly
    new_ev_records: list[dict[str, Any]] = []
    downgraded_ids: list[str] = []
    updated_provenance_ids: list[str] = []

    for b in books:
        bid = b["book_id"]
        aid = b.get("asset_id") or ""
        asset_info = asset_map.get(aid, {})
        old_ev = old_ev_map.get(bid, {})
        old_rel = b.get("semantic_relation")

        if asset_info:
            if b.get("canonical_asset_title") != asset_info["title"]:
                updated_provenance_ids.append(bid)
            b["canonical_asset_title"] = asset_info["title"]
            b["source_title"] = asset_info["title"]
            b["source_authors"] = asset_info["authors"]
            b["source_edition"] = asset_info["edition"]
            b["source_license"] = asset_info["license"]

        # Determine semantic_relation under strict Stage C rules
        if bid in DOWNGRADED_TO_RELATED:
            sem_rel = SemanticRelationClass.RELATED_RESOURCE_ONLY.value
            counts = False
            rationale, covered, missing = DOWNGRADED_TO_RELATED[bid]
            conf = 0.45
            downgraded_ids.append(bid)
        elif bid in STRICT_SAME_WORK_EDITIONS:
            sem_rel = SemanticRelationClass.SAME_WORK_ALIAS_OR_EDITION.value
            counts = True
            ed_label, rationale, covered, missing = STRICT_SAME_WORK_EDITIONS[bid]
            conf = 0.94
        elif bid in STRICT_VERIFIED_EQUIVALENT:
            sem_rel = SemanticRelationClass.VERIFIED_EQUIVALENT.value
            counts = True
            rationale, covered, missing, conf = STRICT_VERIFIED_EQUIVALENT[bid]
        elif bid == "AG-010":
            sem_rel = SemanticRelationClass.PARTIAL_SOURCE.value
            counts = False
            rationale = "Official author companion repo (rasbt/LLMs-from-scratch) contains Appendices A-E and runnable code, not Manning print prose Chapters 1-7."
            covered = ["Appendix A (PyTorch)", "Appendix D/E (LoRA)", "Chapter code implementations"]
            missing = ["Manning print narrative Chapters 1-7"]
            conf = 0.65
        elif old_rel == SemanticRelationClass.EXACT_WORK.value:
            sem_rel = SemanticRelationClass.EXACT_WORK.value
            counts = True
            rationale = f"Exact catalog work verified in physical asset {aid} ('{asset_info.get('title', b['title'])}')."
            covered = old_ev.get("covered_topics") or [b["title"]]
            missing = []
            conf = 1.0
        else:
            sem_rel = SemanticRelationClass.RELATED_RESOURCE_ONLY.value
            counts = False
            rationale = old_ev.get("rationale") or f"Commercial/external target work '{b['title']}' is not acquired; mapped only to related open supporting asset {aid} ('{asset_info.get('title', '')}')."
            covered = old_ev.get("covered_topics") or []
            missing = old_ev.get("missing_topics") or [f"Full work: {b['title']}"]
            conf = 0.40

        b["semantic_relation"] = sem_rel
        b["counts_as_covered"] = counts
        b["evidence_id"] = f"EV-{bid}"
        if sem_rel == SemanticRelationClass.EXACT_WORK.value and aid:
            b["license_or_access_notes"] = asset_info.get("license") or b.get("license_or_access_notes") or "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS"

        new_ev_records.append({
            "evidence_id": f"EV-{bid}",
            "book_id": bid,
            "target_title": b["title"],
            "target_authors": b.get("authors") or "",
            "target_edition": b.get("edition") or "",
            "canonical_work_id": b.get("work_id") or "",
            "asset_id": aid,
            "source_title": asset_info.get("title") or "",
            "source_authors": asset_info.get("authors") or "",
            "edition_or_version": asset_info.get("edition") or "",
            "source_license": asset_info.get("license") or "PUBLIC_OPEN_ACCESS_CHECK_RIGHTS",
            "semantic_relation": sem_rel,
            "counts_as_covered": counts,
            "confidence": conf,
            "rationale": rationale,
            "toc_outline": old_ev.get("toc_outline") or [],
            "matched_topics": covered,
            "covered_topics": covered,
            "missing_topics": missing,
            "evidence_file_paths": old_ev.get("evidence_file_paths") or [],
            "evaluated_at": now,
        })

    # Write updated manifest & evidence JSON
    write_manifest(manifest, manifest_path)
    ev_path.write_text(json.dumps({"generated_utc": now, "total_records": len(new_ev_records), "records": new_ev_records}, indent=2), encoding="utf-8")

    # 3. Sync source_registry.db
    conn = sqlite3.connect(str(settings.source_registry_db))
    conn.row_factory = sqlite3.Row
    _ensure_v2_tables(conn)
    try:
        # Upsert book_assets
        for aid, info in sorted(asset_map.items()):
            conn.execute(
                """
                INSERT INTO book_assets (asset_id, canonical_asset_title, source_authors, source_edition, source_license, file_path, sha256, provenance_verified_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    canonical_asset_title=excluded.canonical_asset_title,
                    source_authors=excluded.source_authors,
                    source_edition=excluded.source_edition,
                    source_license=excluded.source_license,
                    file_path=excluded.file_path,
                    sha256=excluded.sha256,
                    provenance_verified_at=excluded.provenance_verified_at
                """,
                (aid, info["title"], info["authors"], info["edition"], info["license"], info["file_path"], info["sha256"], now),
            )

        # Clear stale duplicate evidence rows so each book_id has strictly 1 canonical EV-<book_id> row
        conn.execute("DELETE FROM book_equivalence_evidence")

        # Update catalog_book_entries, asset_book_relationships, book_equivalence_evidence, audit history
        for b, ev in zip(books, new_ev_records):
            bid = b["book_id"]
            aid = b.get("asset_id") or ""
            prev_row = conn.execute("SELECT semantic_relation FROM catalog_book_entries WHERE book_id = ?", (bid,)).fetchone()
            prev_rel = prev_row["semantic_relation"] if prev_row else None

            conn.execute(
                """
                UPDATE catalog_book_entries
                SET semantic_relation = ?, counts_as_covered = ?, evidence_id = ?, license_or_access_notes = ?, updated_at = ?
                WHERE book_id = ?
                """,
                (ev["semantic_relation"], 1 if ev["counts_as_covered"] else 0, ev["evidence_id"], b.get("license_or_access_notes") or "", now, bid),
            )
            conn.execute(
                """
                UPDATE asset_book_relationships
                SET semantic_relation = ?, counts_as_covered = ?, confidence = ?, rationale = ?, reviewer_rule_id = ?, evaluated_at = ?
                WHERE book_id = ?
                """,
                (ev["semantic_relation"], 1 if ev["counts_as_covered"] else 0, ev["confidence"], ev["rationale"], "REMED-V2-STRICT", now, bid),
            )
            conn.execute(
                """
                INSERT INTO book_equivalence_evidence (evidence_id, book_id, canonical_work_id, asset_id, semantic_relation, decision, confidence, evidence_json, evaluated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_id) DO UPDATE SET
                    semantic_relation=excluded.semantic_relation,
                    decision=excluded.decision,
                    confidence=excluded.confidence,
                    evidence_json=excluded.evidence_json,
                    evaluated_at=excluded.evaluated_at
                """,
                (ev["evidence_id"], bid, ev["canonical_work_id"], aid, ev["semantic_relation"], "COVERED" if ev["counts_as_covered"] else "NOT_COVERED", ev["confidence"], json.dumps(ev), now),
            )
            if prev_rel and prev_rel != ev["semantic_relation"]:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO catalog_mapping_audit_history (audit_id, book_id, asset_id, previous_match_label, remediated_semantic_relation, change_reason, recorded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (f"AUD-V2-{bid}", bid, aid, prev_rel, ev["semantic_relation"], ev["rationale"], now),
                )

        # Sync docs_corpus_registry with full page-level accounting
        for d in docs:
            conn.execute(
                """
                INSERT INTO docs_corpus_registry (
                    doc_id, canonical_doc_id, title, url, normalized_url, completeness_status,
                    pages_discovered, pages_fetched, pages_extracted, pages_skipped,
                    excluded_license_changelog, excluded_oversized, excluded_boilerplate_stubs, failed_pages,
                    word_count, cap_hit, sha256, local_dir, source_id, version, license_provenance, verified_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    canonical_doc_id=excluded.canonical_doc_id,
                    completeness_status=excluded.completeness_status,
                    pages_discovered=excluded.pages_discovered,
                    pages_fetched=excluded.pages_fetched,
                    pages_extracted=excluded.pages_extracted,
                    pages_skipped=excluded.pages_skipped,
                    excluded_license_changelog=excluded.excluded_license_changelog,
                    excluded_oversized=excluded.excluded_oversized,
                    excluded_boilerplate_stubs=excluded.excluded_boilerplate_stubs,
                    failed_pages=excluded.failed_pages,
                    word_count=excluded.word_count,
                    cap_hit=excluded.cap_hit,
                    sha256=excluded.sha256,
                    local_dir=excluded.local_dir,
                    source_id=excluded.source_id,
                    version=excluded.version,
                    license_provenance=excluded.license_provenance,
                    verified_at=excluded.verified_at,
                    notes=excluded.notes
                """,
                (
                    d["doc_id"], d.get("canonical_doc_id") or f"DOC-CANON-{d['doc_id']}", d["title"], d["url"], d.get("normalized_url") or d["url"],
                    d.get("completeness_status") or "", int(d.get("pages_discovered") or 0), int(d.get("pages_fetched") or 0),
                    int(d.get("pages_extracted") or 0), int(d.get("pages_skipped") or 0),
                    int(d.get("excluded_license_changelog") or 0), int(d.get("excluded_oversized") or 0),
                    int(d.get("excluded_boilerplate_stubs") or 0), int(d.get("failed_pages") or 0),
                    int(d.get("word_count") or 0), 1 if d.get("cap_hit") else 0, d.get("sha256") or "",
                    d.get("local_dir") or "", d.get("source_id") or "", d.get("version") or "",
                    d.get("license_provenance") or "", d.get("verified_at") or now, d.get("notes") or "",
                ),
            )
        conn.commit()
    finally:
        conn.close()

    # 4. Rebuild Knowledge Graph catalog-to-asset edges cleanly in aekb_platform.db
    store = SQLitePlatformStore(settings.platform_db)
    with store._connect() as pconn:
        pconn.execute(
            "DELETE FROM knowledge_relationships WHERE relationship_id LIKE 'REL-CAT-%' "
            "OR (from_knowledge_id LIKE 'ASSET-%' AND to_knowledge_id LIKE 'CATBOOK-%')"
        )
        pconn.commit()

    rel_to_edge = {
        SemanticRelationClass.EXACT_WORK.value: RelationshipType.IS_EXACT_SOURCE_OF,
        SemanticRelationClass.SAME_WORK_ALIAS_OR_EDITION.value: RelationshipType.IS_EDITION_OF,
        SemanticRelationClass.VERIFIED_EQUIVALENT.value: RelationshipType.IS_EQUIVALENT_TO,
        SemanticRelationClass.PARTIAL_SOURCE.value: RelationshipType.RELATED_TO,
        SemanticRelationClass.RELATED_RESOURCE_ONLY.value: RelationshipType.RELATED_TO,
    }
    kg_edges_written = 0
    for b in books:
        aid = b.get("asset_id") or ""
        if not aid:
            continue
        etype = rel_to_edge.get(b["semantic_relation"], RelationshipType.RELATED_TO)
        store.upsert_relationship(
            KnowledgeRelationship(
                relationship_id=f"REL-CAT-{b['book_id']}",
                from_knowledge_id=aid,
                relationship_type=etype,
                to_knowledge_id=f"CATBOOK-{b['book_id']}",
                confidence=1.0 if b["counts_as_covered"] else 0.4,
                relationship_status="project_validated" if b["counts_as_covered"] else "inferred",
                provenance_ids=[b.get("canonical_source_id") or aid, f"EV-{b['book_id']}"],
                rationale=f"Catalog {b['book_id']} ({b['semantic_relation']}) -> {aid}",
            )
        )
        kg_edges_written += 1

    # Return live counts from DB
    conn = sqlite3.connect(str(settings.source_registry_db))
    try:
        counts = dict(conn.execute("SELECT semantic_relation, COUNT(*) FROM catalog_book_entries GROUP BY semantic_relation").fetchall())
        doc_counts = dict(conn.execute("SELECT completeness_status, COUNT(*) FROM docs_corpus_registry GROUP BY completeness_status").fetchall())
    finally:
        conn.close()

    return {
        "total_books": len(books),
        "total_assets": len(asset_map),
        "downgraded_ids": downgraded_ids,
        "updated_provenance_count": len(updated_provenance_ids),
        "semantic_counts": counts,
        "doc_counts": doc_counts,
        "kg_edges_written": kg_edges_written,
    }
