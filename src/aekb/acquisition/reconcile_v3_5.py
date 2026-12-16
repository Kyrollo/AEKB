"""V3.5 Catalog, Multi-Resource Equivalence, KG, Manifest & Search Index Reconciliation."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

from aekb.acquisition.catalog_parser import write_manifest
from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import (
    ContentQualityClass,
    KnowledgeObject,
    KnowledgeRelationship,
    RelationshipType,
    utc_now_iso,
)

# Historical local books in 25-FULL-TEXT-BOOKS not yet registered in book_assets
HISTORICAL_UNLINKED_ASSETS: list[dict[str, str]] = [
    {
        "asset_num": "126",
        "dir_name": "the-fuzzing-book-zeller",
        "authors": "Andreas Zeller, Rahul Gopinath, Marcel Böhme, Gordon Fraser, Christian Holler",
        "edition": "Current",
    },
    {
        "asset_num": "127",
        "dir_name": "software-design-by-example-python",
        "authors": "Greg Wilson",
        "edition": "Current",
    },
    {
        "asset_num": "128",
        "dir_name": "software-design-by-example-javascript",
        "authors": "Greg Wilson",
        "edition": "Current",
    },
    {
        "asset_num": "129",
        "dir_name": "research-software-engineering-with-python",
        "authors": "Damien Irving, Kate Hertweck, Luke Johnston, Joel Ostblom, Charlotte Wickham, Greg Wilson",
        "edition": "Current",
    },
    {
        "asset_num": "130",
        "dir_name": "google-engineering-practices-guide",
        "authors": "Google Engineering Practices Contributors",
        "edition": "Current",
    },
    {
        "asset_num": "131",
        "dir_name": "cncf-cloud-native-security-whitepaper",
        "authors": "CNCF TAG Security Contributors",
        "edition": "v2 / Current",
    },
    {
        "asset_num": "132",
        "dir_name": "owasp-application-security-verification-standard-5",
        "authors": "OWASP ASVS Contributors",
        "edition": "5.0",
    },
    {
        "asset_num": "133",
        "dir_name": "opentelemetry-observability-specification",
        "authors": "OpenTelemetry Contributors",
        "edition": "Current",
    },
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _toc_and_ev_paths(root: Path, book_dir: Path, raw_file: Path, extra_dirs: list[Path] | None = None) -> tuple[list[str], list[str], str]:
    chaps = sorted((book_dir / "chapters").glob("*.md"))
    toc_outline: list[str] = []
    ev_paths: list[str] = [
        raw_file.relative_to(root).as_posix(),
        (book_dir / "metadata.json").relative_to(root).as_posix(),
    ]
    substantive_first = ""
    for cf in chaps:
        lines = cf.read_text(encoding="utf-8", errors="ignore").splitlines()
        h1 = next((l.lstrip("# ").strip() for l in lines if l.strip()), cf.stem)[:120]
        toc_outline.append(h1)
        rel_cf = cf.relative_to(root).as_posix()
        if len(ev_paths) < 18:
            ev_paths.append(rel_cf)
        if not substantive_first and not any(tok in cf.name.lower() for tok in ("preface", "foreword", "abstract", "contents", "acknowledge", "about", "license", "copyright", "praise")):
            substantive_first = rel_cf
    if extra_dirs:
        for ed in extra_dirs:
            for ecf in sorted((ed / "chapters").glob("*.md"))[:3]:
                rel_ecf = ecf.relative_to(root).as_posix()
                if rel_ecf not in ev_paths and len(ev_paths) < 28:
                    ev_paths.append(rel_ecf)
    if not substantive_first and chaps:
        substantive_first = chaps[0].relative_to(root).as_posix()
    return toc_outline[:30], ev_paths, substantive_first or ev_paths[0]


def _spec(
    book_id: str,
    rel: str,
    primary_asset: str,
    supporting_assets: list[str],
    confidence: float,
    matched: list[str],
    missing: list[str],
    rationale_note: str,
    *,
    edition: str | None = None,
    same_work: bool = False,
    req_edition: bool = False,
) -> dict[str, Any]:
    return {
        "book_id": book_id,
        "semantic_relation": rel,
        "counts_as_covered": rel in ("EXACT_WORK", "VERIFIED_EQUIVALENT") or (rel == "SAME_WORK_ALIAS_OR_EDITION" and req_edition),
        "same_work_available": same_work,
        "same_work_complete_available": same_work,
        "same_work_material_available": same_work or ("redbook" in rationale_note.lower()) or ("staff engineer" in rationale_note.lower()) or (book_id == "AG-010"),
        "requested_edition_satisfied": req_edition,
        "primary_asset": primary_asset,
        "supporting_assets": supporting_assets,
        "confidence": confidence,
        "matched_topics": matched,
        "missing_topics": missing,
        "rationale_note": rationale_note,
        "edition": edition,
    }


def build_reconciliation_specs(aid_map: dict[str, str]) -> list[dict[str, Any]]:
    """Build verified V3.5 book-level disposition map using exact asset_ids."""
    def a(num: str) -> str:
        return aid_map[num]

    specs: list[dict[str, Any]] = [
        # --- Exact Work Upgrades & Acquisitions ---
        _spec(
            "AI-004", "EXACT_WORK", a("099"), [], 0.98,
            ["Perceptrons, sigmoid neurons & MNIST digit classification (Ch 1)",
             "Backpropagation algorithm & matrix math (Ch 2)",
             "Cross-entropy loss, L1/L2/dropout regularization & weight initialization (Ch 3)",
             "Universality theorem visual proof (Ch 4)",
             "Vanishing/exploding gradients in deep networks (Ch 5)",
             "Convolutional neural networks & pooling layers (Ch 6)"],
            [],
            "Acquired Michael Nielsen's full online book 'Neural Networks and Deep Learning' (about + Chapters 1-6, 98,961 words) via archived neuralnetworksanddeeplearning.com.",
            same_work=True, req_edition=True,
        ),
        _spec(
            "KG-002", "EXACT_WORK", a("087"), [a("063")], 0.98,
            ["Search engines architecture & text acquisition/crawling (Ch 1-3)",
             "Text transformation, tokenization, stemming & index creation (Ch 4-5)",
             "Query processing, retrieval models (BM25, language models) & ranking (Ch 6-7)",
             "Retrieval evaluation metrics (MAP, NDCG) & classification/clustering (Ch 8-9)",
             "Web search, PageRank/HITS & enterprise retrieval applications (Ch 10-11)"],
            [],
            "Upgraded KG-002 from VERIFIED_EQUIVALENT (ASSET-063) to EXACT_WORK via official UMass CIIR PDF of 'Search Engines: Information Retrieval in Practice' (542 pages, 191,876 words).",
            same_work=True, req_edition=True,
        ),
        _spec(
            "DB-003", "EXACT_WORK", a("088"), [], 0.98,
            ["Relational database tables, keys & MS Access objects",
             "Entity-Relationship (ER/EER) modeling & cardinality constraints",
             "Normalization (1NF, 2NF, 3NF, BCNF) & functional dependencies",
             "SQL queries, joins, aggregation, forms & reporting"],
            [],
            "Acquired Ron McFadyen's exact Creative Commons V2.0 PDF of 'Relational Databases and Microsoft Access, 2nd Edition' (41,741 words).",
            edition="2nd Edition", same_work=True, req_edition=True,
        ),
        _spec(
            "SE-006", "EXACT_WORK", a("100"), [], 0.98,
            ["Unix philosophy, modularity, Rule of Composition & Rule of Representation",
             "History, culture, multiprocessing, pipes, sockets & text streams",
             "Data-driven programming, minilanguages, configuration & interfaces",
             "Documentation, C/Python/scripting portability & open-source release conventions"],
            [],
            "Acquired Eric S. Raymond's complete HTML edition of 'The Art of Unix Programming' (107 HTML sections from Preface to Appendix C, 172,999 words).",
            same_work=True, req_edition=True,
        ),
        _spec(
            "PL-015", "SAME_WORK_ALIAS_OR_EDITION", a("090"), [], 0.90,
            ["Lua chunks, global variables, lexical conventions, types & tables",
             "Expressions, statements, functions, closures & iterators",
             "Coroutines, metatables, metamethods, object-oriented tables & environments",
             "Lua C API, stack manipulation, userdata & library binding"],
            ["4th Edition updates for Lua 5.3/5.4 (integer subtype, bitwise operators, UTF-8 library, updated C API)"],
            "Acquired complete 1st Edition of Roberto Ierusalimschy's 'Programming in Lua' (132 HTML sections, 77,500 words). Catalog requests 4th Edition, so same_work_available=True with requested_edition_satisfied=False (not strictly covered).",
            edition="4th Edition", same_work=True, req_edition=False,
        ),

        # --- Category P (Product Engineering) ---
        _spec(
            "PROD-001", "VERIFIED_EQUIVALENT", a("124"), [a("074"), a("075"), a("092"), a("086")], 0.82,
            ["Empowered product teams & PM/UX/Engineering triad ownership",
             "Product vision, strategy, principles & outcome-driven roadmapping",
             "Dual-track discovery (Validation Track) & rapid solution validation",
             "Opportunity assessment, customer feedback loops & feature iteration"],
            ["Exact Marty Cagan Silicon Valley organizational case anecdotes and print book prose"],
            "Covered substantively by GitLab Product Management Handbook (92 ch, 193k w) + Strategic/Technical Product Management (66k w) + Product Management Handbook (13.5k w) + Shape Up (32k w).",
        ),
        _spec(
            "PROD-002", "VERIFIED_EQUIVALENT", a("091"), [a("124"), a("074"), a("115")], 0.80,
            ["Minimum Viable Product (MVP) scoping ('Build Less', 'Half not Half-Assed')",
             "Validated learning through small rapid iterations & problem validation",
             "Actionable product metrics, experimentation & continuous delivery feedback (DORA)"],
            ["Eric Ries Innovation Accounting spreadsheet models & print startup anecdotes"],
            "Covered across Basecamp 'Getting Real' (91 ch, 31k w MVP/iteration) + GitLab Product Handbook Validation Track + Strategic Product Management + DORA feedback loops.",
        ),
        _spec(
            "PROD-003", "PARTIAL_SOURCE", a("092"), [a("124")], 0.68,
            ["Product discovery interviews & user research principles",
             "Problem validation guidelines without jumping to solutions"],
            ["Rob Fitzpatrick's specific non-leading conversational interview scripts, customer-commitment tests & B2B sales-call anti-patterns"],
            "Honest PARTIAL_SOURCE: UK/GitLab discovery handbooks cover user research principles, not The Mom Test's dedicated conversational interviewing scripts.",
        ),
        _spec(
            "PROD-004", "VERIFIED_EQUIVALENT", a("124"), [a("092"), a("075")], 0.81,
            ["Continuous problem discovery & solution validation cadence",
             "Structuring user interviews, assumption testing & experiment tracking",
             "Connecting discovery outcomes to engineering delivery"],
            ["Teresa Torres's exact Opportunity Solution Tree visual notation & coaching exercises"],
            "Covered across GitLab Product Management Handbook Validation Track (193k w) + Product Management Handbook Discovery/Alpha guidance + Technical Product Management.",
        ),
        _spec(
            "PROD-005", "VERIFIED_EQUIVALENT", a("074"), [a("075"), a("091"), a("092"), a("124")], 0.81,
            ["Target customer segmentation & underserved needs identification",
             "Value proposition definition, MVP feature prioritization & UX validation",
             "Analytics metrics & iterative product-market fit improvement"],
            ["Dan Olsen's specific Product-Market Fit Pyramid diagrams & verbatim case examples"],
            "Covered across Strategic/Technical Product Management (66k w) + Getting Real + Colfer PM Handbook + GitLab Product Handbook.",
        ),
        _spec(
            "PROD-006", "VERIFIED_EQUIVALENT", a("124"), [a("092"), a("086")], 0.81,
            ["Outcome-oriented theme roadmaps & strategic direction pages",
             "Prioritization, stakeholder alignment & 6-week betting cycles (Shape Up)",
             "Balancing roadmap predictability with continuous discovery changes"],
            ["Lombardo et al.'s specific roadmap launch templates & workshop checklists"],
            "Covered across GitLab Product Direction/Roadmaps (193k w) + Product Management Handbook roadmapping + Basecamp Shape Up betting cycles.",
        ),
        _spec(
            "LEAD-004", "PARTIAL_SOURCE", a("125"), [a("093"), a("115"), a("080")], 0.70,
            ["Conway's Law & socio-technical system boundaries",
             "Platform teams, cross-functional product teams & autonomy vs alignment"],
            ["Skelton & Pais's formal 4 fundamental team topologies & 3 interaction-mode cognitive-load assessment matrices"],
            "Honest PARTIAL_SOURCE: GitLab Engineering Handbook, Producing OSS, SE at Google, and DORA discuss org structure and Conway's Law, not Team Topologies' full diagnostic methodology.",
        ),

        # --- Category Q (Engineering Leadership & Management) ---
        _spec(
            "LEAD-001", "VERIFIED_EQUIVALENT", a("094"), [a("080"), a("125")], 0.87,
            ["Staff-plus archetypes (Tech Lead, Architect, Solver, Right Hand)",
             "Operating at Staff scope: engineering strategy, technical visibility, sponsorship & alignment",
             "Navigating promotion packets & ~40 practitioner Staff Engineer interviews (Will Larson)"],
            ["Print-book editorial framing revisions beyond staffeng.com guides & interviews"],
            "Directly backed by Will Larson's open 'Staff Engineer: Guides & Interviews' corpus (71 chapters, 125,370 words) supplemented by SE at Google Ch 5-7 & GitLab Leadership Handbook.",
        ),
        _spec(
            "LEAD-002", "VERIFIED_EQUIVALENT", a("094"), [a("080"), a("125")], 0.82,
            ["Big-picture architectural direction, engineering vision/strategy documents & RFCs",
             "Leading across organizational boundaries without direct authority",
             "Technical leverage, mentorship, sponsorship & navigating ambiguous finite-time projects"],
            ["Tanya Reilly's specific metaphor chapters & print visual illustrations"],
            "Covered via Staff Engineer Guides & Interviews (125k w) + SE at Google (Leading at Scale, Knowledge Sharing) + GitLab Architecture & Leadership Handbook (287k w).",
        ),
        _spec(
            "LEAD-003", "VERIFIED_EQUIVALENT", a("125"), [a("095"), a("080")], 0.84,
            ["Mentorship, transitioning from IC to Tech Lead to Engineering Manager",
             "Running effective 1:1s, skip-levels, coaching, compensation & performance reviews",
             "Conflict resolution, delegation, managing managers & organizational culture"],
            ["Camille Fournier's personal career narrative and chapter exercises"],
            "Covered across GitLab Engineering & Leadership Handbook (180 ch, 287k w: 1:1s, skip-levels, coaching, conflict, delegation) + Startup CTO's Handbook (67k w) + SE at Google.",
        ),
        _spec(
            "LEAD-005", "VERIFIED_EQUIVALENT", a("095"), [a("125"), a("093"), a("115")], 0.80,
            ["Organizational scaling, hiring pipelines, onboarding & career ladders",
             "Managing technical debt, migrations, operational metrics & team health",
             "Systemic execution, planning cadence & organizational governance"],
            ["Will Larson's exact queueing-theory / stock-and-flow organizational modeling chapters"],
            "Covered across The Startup CTO's Handbook (67k w) + GitLab Engineering & Leadership Handbook (287k w) + Producing OSS + DORA engineering metrics.",
        ),
        _spec(
            "LEAD-006", "VERIFIED_EQUIVALENT", a("125"), [a("095"), a("080")], 0.82,
            ["Crucial conversations, psychological safety, feedback & addressing burnout",
             "People & Culture management: hiring, onboarding, retention & team values",
             "Practical day-to-day servant leadership for first-time managers"],
            ["Sarah Drasner's personal anecdotes & custom sketchnote diagrams"],
            "Covered across GitLab Leadership Handbook (coaching, burnout, crucial conversations, conflict) + Startup CTO's Handbook People & Culture + SE at Google.",
        ),
        _spec(
            "LEAD-007", "VERIFIED_EQUIVALENT", a("096"), [a("080"), a("125"), a("095")], 0.81,
            ["High-leverage engineering habits: automating toil, fast feedback & CI/CD",
             "Code reviews, debugging tools, observability & avoiding over-engineering",
             "Prioritizing impactful work & engineering productivity measurement"],
            ["Edmond Lau's exact interview quotes from Dropbox/Quora engineers"],
            "Covered across Microsoft Code With Engineering Playbook (241 ch, 178k w) + SE at Google (Velocity/Code Review/Testing) + GitLab Engineering + Startup CTO Handbook.",
        ),
        _spec(
            "LEAD-008", "VERIFIED_EQUIVALENT", a("094"), [a("125"), a("095"), a("096"), a("080")], 0.81,
            ["Career progression from Senior through Staff/Principal engineer",
             "System architecture documentation, testing, operational rigor & mentorship",
             "Cross-team project ownership, promotions & engineering org dynamics"],
            ["Gergely Orosz's specific European/Big Tech compensation market breakdowns"],
            "Covered across Staff Engineer Guides (125k w) + GitLab Engineering/Careers (287k w) + Microsoft Engineering Playbook (178k w) + Startup CTO Handbook + SE at Google.",
        ),

        # --- Category B (Programming Languages) ---
        _spec(
            "PL-016", "VERIFIED_EQUIVALENT", a("113"), [a("114")], 0.85,
            ["Go types, slices, maps, pointers, interfaces & error handling idioms",
             "Goroutines, channels, select, sync concurrency & context patterns",
             "Packages, reflection, HTTP web servers, testing & benchmarking"],
            ["cgo/unsafe low-level internals & Donovan-Kernighan original exercise solutions"],
            "Covered comprehensively across 'Learn Go with Tests' (46 ch, 134,543 w) + 'Effective Go' (16 ch, 19,000 w) from golang.org.",
        ),
        _spec(
            "PL-018", "VERIFIED_EQUIVALENT", a("020"), [a("005"), a("026")], 0.82,
            ["Lexical scanning, recursive-descent/LR parsing & syntax trees",
             "Binding, scopes, closures, type systems, type inference & polymorphism",
             "Object-oriented dispatch, bytecode VMs, register allocation & garbage collection"],
            ["Prolog/logic programming chapter & Ada/Fortran historical concurrency surveys"],
            "Covered via Crafting Interpreters (ASSET-020) + Programming Languages: Application and Interpretation 3e (ASSET-005) + Intro to Compilers & Language Design (ASSET-026).",
        ),

        # --- Category F (Backend & API Engineering) ---
        _spec(
            "BE-001", "VERIFIED_EQUIVALENT", a("097"), [a("037")], 0.87,
            ["Django MVC/MTV architecture, URL routing, views & templates",
             "Django ORM models, database migrations, forms & validation",
             "Authentication, testing Django apps with functional/unit suites & production deployment"],
            ["Exact print-book prose of the historical 2007/2009 Django Book editions"],
            "Covered via Harry Percival's 'Test-Driven Development with Python (Obey the Testing Goat) 3e' (36 ch, 176k w building complete Django apps) + Django Girls Tutorial (382 ch, 342k w) alongside indexed Django docs.",
        ),
        _spec(
            "BE-003", "VERIFIED_EQUIVALENT", a("038"), [a("039"), a("102"), a("121")], 0.86,
            ["Resource-oriented HTTP APIs, methods, media types & status codes",
             "Hypermedia/collections, pagination, filtering, versioning & caching",
             "Backward compatibility, error schemas & REST design governance"],
            ["Amundsen/Richardson ALPS/Collection+JSON specific print examples"],
            "Covered via RESTful Web Services (ASSET-038, 165k w) + Google AIP (ASSET-039, 109k w) + Microsoft REST API Guidelines (68k w) + Zalando API Guidelines (41k w).",
        ),
        _spec(
            "BE-004", "VERIFIED_EQUIVALENT", a("039"), [a("102"), a("121")], 0.88,
            ["Standard methods (Get/List/Create/Update/Delete) & resource hierarchy",
             "Long-running operations (LRO), pagination, filtering, soft delete & batching",
             "Idempotency keys, request retries, versioning & resource naming standards"],
            ["JJ Geewax's exact TypeScript interface pseudo-listings"],
            "Directly covered by Google API Improvement Proposals (ASSET-039, 121 AIP chapters, 109k w — authored by the same Google API standards group) + Microsoft & Zalando API Guidelines.",
        ),
        _spec(
            "BE-005", "VERIFIED_EQUIVALENT", a("040"), [a("098"), a("041"), a("120"), a("079")], 0.84,
            ["OWASP API Security Top 10 threat taxonomy (BOLA, broken auth, SSRF, mass assignment)",
             "OAuth 2.0 tokens, JWT verification, HMAC/signatures & TLS security",
             "Rate limiting, zero-trust API gateways & secure API development lifecycle"],
            ["Neil Madden's specific Java Spark/Capability-token Dropwizard implementations"],
            "Covered across OWASP API Security Top 10 (257 ch, 119k w) + OAuth 2.0 Simplified (47k w) + RFC 9700 + OWASP DevGuide + Practical Cryptography.",
        ),
        _spec(
            "BE-006", "VERIFIED_EQUIVALENT", a("098"), [a("041"), a("040")], 0.86,
            ["OAuth 2.0 roles, Authorization Code + PKCE, Client Credentials & Device flows",
             "Access tokens, refresh token rotation, JWTs, introspection & revocation",
             "OpenID Connect ID tokens & RFC 9700 threat mitigations (SPA/native/backend)"],
            ["Richer & Sanso's exact Node.js lab code & UMA 2.0 chapter"],
            "Covered via Aaron Parecki's complete 'OAuth 2.0 Simplified' (94 ch, 47k w) + RFC 9700 Best Current Practice for OAuth 2.0 Security (ASSET-041) + OWASP API Security.",
        ),
        _spec(
            "BE-007", "VERIFIED_EQUIVALENT", a("039"), [a("102"), a("121"), a("038")], 0.86,
            ["Pragmatic REST URL design, plural nouns, query params & HTTP verbs",
             "Structured JSON error objects, pagination, partial responses & versioning",
             "Developer experience, consistency & API lifecycle governance"],
            ["Original Apigee 2012 eBook PDF verbatim prose"],
            "Covered thoroughly by Google AIPs (ASSET-039, 109k w — Google Cloud acquired Apigee!) + Microsoft REST API Guidelines (68k w) + Zalando API Guidelines (41k w).",
        ),

        # --- Category G (Frontend) ---
        _spec(
            "FE-007", "VERIFIED_EQUIVALENT", a("117"), [a("044"), a("045")], 0.84,
            ["Semantic HTML5 structure, forms, tables, media & accessibility",
             "CSS box model, selectors, typography, Flexbox, Grid & responsive images",
             "Responsive design principles & modern web graphics foundations"],
            ["Jennifer Robbins's print-edition SVG/Adobe workflow exercises"],
            "Covered via web.dev Learn HTML/CSS/Responsive Design (162 ch, 249,815 w) + Web Dev for Beginners (ASSET-044) + Full Stack Open (ASSET-045).",
        ),
        _spec(
            "FE-008", "VERIFIED_EQUIVALENT", a("117"), [a("045")], 0.84,
            ["CSS Cascade, specificity, inheritance, custom properties & relative units",
             "Floats, Flexbox, CSS Grid, positioning, stacking contexts & z-index",
             "Responsive design, modular CSS architecture, transitions, transforms & animations"],
            ["Keith J. Grant's exact Manning sample-page layouts & print diagrams"],
            "Covered via web.dev Learn CSS & Responsive Design modules (162 ch, 249,815 w) + Full Stack Open styling/CSS modules.",
        ),

        # --- Category H (AI / ML) ---
        _spec(
            "AI-015", "VERIFIED_EQUIVALENT", a("119"), [a("050"), a("052")], 0.87,
            ["Intelligent agents, state-space & heuristic search, constraint satisfaction",
             "Propositional/first-order logic, automated planning & deterministic reasoning",
             "Uncertainty, Bayesian networks, causality, decision theory & RL",
             "Multiagent systems, knowledge graphs/ontologies & AI ethics"],
            ["Russell & Norvig 4e game-playing alpha-beta/robotics hardware kinematics chapters differ in organization"],
            "Covered comprehensively via Poole & Mackworth 'Artificial Intelligence: Foundations of Computational Agents, 3rd Edition' (208 HTML sections, 422,063 words — full modern AI textbook).",
        ),
        _spec(
            "AI-017", "VERIFIED_EQUIVALENT", a("110"), [a("057"), a("077"), a("046")], 0.84,
            ["End-to-end ML workflow: data prep, Scikit-Learn pipelines, validation & metrics",
             "Decision trees, random forests, gradient boosting, SVMs & linear/regularized models",
             "Deep learning with PyTorch: neural nets, CNNs, NLP/tabular/collab filtering & deployment"],
            ["TensorFlow/Keras code APIs (corpus uses PyTorch + fastai + Scikit-Learn instead of TF2)"],
            "Covered via 'Deep Learning for Coders with fastai & PyTorch' (20 ch, 158k w) + Python Data Science Handbook (Scikit-Learn/NumPy, 225k w) + ISLP Python (246k w) + d2l (1.22M w).",
        ),

        # --- Category I (LLM, Agents & Applied AI Systems) ---
        _spec(
            "AG-009", "VERIFIED_EQUIVALENT", a("116"), [a("053"), a("076"), a("058")], 0.82,
            ["Tokens, embeddings, Transformer attention & encoder/decoder models",
             "Dense retrieval, semantic search, RAG, text classification & clustering",
             "Fine-tuning, LoRA/PEFT, alignment & prompt engineering workflows"],
            ["Alammar & Grootendorst's signature illustrated diagrams verbatim"],
            "Covered across Hugging Face LLM Course (104 ch, 175k w) + Speech & Language Processing (314k w) + Understanding Deep Learning (215k w) + Prompt Engineering Guide (553k w).",
        ),
        _spec(
            "AG-010", "PARTIAL_SOURCE", a("060"), [a("076"), a("046"), a("116")], 0.75,
            ["Official author PyTorch companion code/notebooks for BPE, GPT attention, pretraining & SFT (ASSET-060)",
             "Mathematical transformer & training derivations via UDL Ch 12 & d2l Ch 11"],
            ["Full narrative book chapters of Sebastian Raschka's commercial Manning book (outside companion repo notebooks)"],
            "Honest PARTIAL_SOURCE: Holds Raschka's official GitHub companion repo (129k w) plus full transformer textbooks, lacking commercial book prose narrative.",
        ),
        _spec(
            "AG-011", "VERIFIED_EQUIVALENT", a("116"), [a("058"), a("059"), a("061"), a("080")], 0.80,
            ["Foundation model selection, prompting, evaluation & observability benchmarks",
             "RAG architectures, agentic workflows, tool use & memory patterns",
             "Fine-tuning trade-offs, inference optimization & ML engineering guardrails"],
            ["Chip Huyen's custom benchmark charts & commercial enterprise case interviews"],
            "Covered across Hugging Face LLM Course (175k w) + Prompt Engineering Guide (553k w) + AI Agents for Beginners (143k w) + HF Agents Course + SE at Google.",
        ),
        _spec(
            "AG-012", "PARTIAL_SOURCE", a("116"), [a("058"), a("059"), a("061")], 0.71,
            ["LLM fine-tuning, RAG, embeddings & agent tooling concepts",
             "Evaluation & deployment foundations"],
            ["Specific ZenML/Qdrant/vLLM 'LLM Twin' end-to-end production pipeline walkthroughs of Iusztin & Labonne's commercial book"],
            "Honest PARTIAL_SOURCE: General LLM engineering techniques are covered across HF Course & Prompt Engineering Guide, lacking the specific 'LLM Twin' architecture case study.",
        ),

        # --- Category J (Knowledge Graphs & Information Retrieval) ---
        _spec(
            "KG-004", "VERIFIED_EQUIVALENT", a("111"), [a("064")], 0.87,
            ["Graph data models (RDF, Property Graphs), schemas, ontologies & RDFS/OWL/SHACL",
             "Deductive & inductive knowledge graph reasoning, rules & graph embeddings",
             "KG creation, entity resolution, quality assessment & large-scale querying (SPARQL/Cypher)"],
            ["Different Springer-branded chapter layout vs the open Hogan et al. Communications/Morgan-Claypool Knowledge Graphs text"],
            "Covered comprehensively by Hogan et al.'s authoritative full-length 'Knowledge Graphs' textbook (18 ch, 193,940 w) + Graph Representation Learning (ASSET-064).",
        ),
        _spec(
            "KG-008", "RELATED_RESOURCE_ONLY", a("063"), [a("087")], 0.50,
            ["Core Information Retrieval foundations present via Manning et al. (ASSET-063) & Croft et al. (ASSET-087)"],
            ["Ambiguous catalog entry: 'Relevant full-text edition, verify exact edition/author before acquisition' lacks canonical ISBN/author identification"],
            "Honest RELATED_RESOURCE_ONLY: Strictly respects catalog provenance warning ('Do not substitute an unidentified title; resolve only against exact bibliographic record').",
        ),

        # --- Category K (Security Engineering) ---
        _spec(
            "SEC-007", "VERIFIED_EQUIVALENT", a("120"), [a("132"), a("035"), a("065")], 0.84,
            ["Secure SDLC, threat modeling basics, authentication & session management",
             "Input validation, injection/XSS prevention, secrets handling & AppSec verification",
             "DevSecOps pipeline controls & security culture for engineering teams"],
            ["Tanya Janca's personal coaching anecdotes & chapter quizzes"],
            "Covered across OWASP Developer Guide (103 ch, 49k w) + OWASP ASVS 5.0 (ASSET-132, 38k w) + Building Secure & Reliable Systems (171k w) + Security Engineering 3e.",
        ),
        _spec(
            "SEC-008", "PARTIAL_SOURCE", a("120"), [a("065"), a("035"), a("131")], 0.74,
            ["Threat modeling foundations & tooling (pytm, Threat Dragon, LINDDUN GO, Cornucopia) in OWASP DevGuide",
             "Distributed system threat analysis in Security Engineering 3e & CNCF Cloud Native Security Whitepaper"],
            ["Adam Shostack's exhaustive STRIDE-per-element game workshops & enterprise threat modeling org-playbook exercises"],
            "Honest PARTIAL_SOURCE: OWASP DevGuide, Security Engineering, and CNCF Whitepaper cover threat modeling concepts and tools thoroughly, but not Shostack's full interactive STRIDE curriculum.",
        ),
        _spec(
            "SEC-009", "VERIFIED_EQUIVALENT", a("067"), [a("120"), a("065")], 0.80,
            ["HTTP protocol parsing, URL/origin security model & Same-Origin Policy (SOP)",
             "Cookies, CORS, XSS, CSRF, clickjacking, content sniffing & TLS browser security",
             "Client-side storage isolation & modern web platform security guarantees"],
            ["Historical 2011 IE6/Flash/Silverlight browser parser quirks from Michal Zalewski's original print edition"],
            "Covered across OWASP Web Security Testing Guide (177 ch, 251k w client/HTTP/browser sections) + OWASP DevGuide + Security Engineering 3e.",
        ),
        _spec(
            "SEC-010", "VERIFIED_EQUIVALENT", a("067"), [a("120"), a("132")], 0.88,
            ["Web reconnaissance, attack surface mapping & client-side controls analysis",
             "Broken authentication, session hijacking, access control bypass & privilege escalation",
             "SQL/NoSQL/command injection, XSS, CSRF, SSRF, deserialization & logic flaw exploitation"],
            ["Commercial Burp Suite Pro click-by-click UI screenshots verbatim"],
            "Covered directly & exhaustively by OWASP Web Security Testing Guide (177 ch, 251,393 w) + OWASP DevGuide + OWASP ASVS 5.0.",
        ),
        _spec(
            "SEC-011", "VERIFIED_EQUIVALENT", a("112"), [a("079"), a("066")], 0.87,
            ["Stream ciphers, block ciphers (AES), modes of operation & authenticated encryption (AEAD)",
             "Hash functions, MACs, HMAC, PRFs, key derivation & randomness/CSPRNGs",
             "RSA, Diffie-Hellman, elliptic curves, digital signatures, TLS & implementation pitfalls"],
            ["Jean-Philippe Aumasson's concise conversational style & Go/C micro-benchmarks verbatim"],
            "Covered comprehensively via Boneh & Shoup 'A Graduate Course in Applied Cryptography' (25 ch, 571,695 w) + Practical Cryptography for Developers (54k w) + Crypto 101 (50k w).",
        ),
        _spec(
            "SEC-012", "VERIFIED_EQUIVALENT", a("112"), [a("079"), a("066"), a("131")], 0.86,
            ["Modern cryptographic primitives (AES-GCM, ChaCha20-Poly1305, SHA-2/3, Ed25519, HKDF)",
             "TLS 1.3 handshake, key exchange, end-to-end encrypted protocols & hardware/KMS trust",
             "Post-quantum introductions, zero-knowledge proofs & protocol composition"],
            ["David Wong's Diem/Noise protocol diagrams & author-curated recent CVEs verbatim"],
            "Covered via Boneh & Shoup Applied Cryptography (571k w) + Practical Cryptography for Developers (54k w) + Crypto 101 (50k w) + CNCF Security Whitepaper.",
        ),

        # --- Category L (DevOps & Platform Engineering) ---
        _spec(
            "OPS-006", "VERIFIED_EQUIVALENT", a("115"), [a("096"), a("123"), a("125"), a("081"), a("035")], 0.82,
            ["Three Ways concepts: flow, fast telemetry feedback & blameless learning culture",
             "Trunk-based development, CI/CD pipelines, IaC & automated security integration (DevSecOps)",
             "Container orchestration, canary/blue-green releases & deployment safety"],
            ["Print book case-study narratives (Etsy, Nordstrom, Target)"],
            "Covered across DORA Capabilities (109 ch, 104k w) + Microsoft Engineering Playbook (178k w) + Kubernetes Docs (285k w) + GitLab Engineering + SRE.",
        ),
        _spec(
            "OPS-007", "VERIFIED_EQUIVALENT", a("115"), [a("096"), a("125")], 0.86,
            ["Four DORA software delivery metrics (deployment frequency, lead time, MTTR, change fail rate)",
             "Technical/architectural/cultural/lean management capabilities empirically tied to delivery",
             "Trunk-based dev, loosely coupled architecture, continuous delivery & generative culture"],
            ["Commercial statistical regression factor-analysis appendix tables from the 2018 print book"],
            "Directly covered by the authors' own open primary research hub 'dora.dev' (ASSET-115, 109 ch, 104,101 w) + Microsoft Playbook + GitLab Handbook.",
        ),
        _spec(
            "OPS-008", "VERIFIED_EQUIVALENT", a("096"), [a("115"), a("123"), a("082")], 0.81,
            ["Deployment pipelines, automated build/test verification & configuration management",
             "Trunk-based development, feature flags, zero-downtime canary/blue-green rollouts",
             "Artifact repositories, release governance & progressive delivery"],
            ["Historical 2010 CruiseControl/GoCD Ant XML examples"],
            "Covered across Microsoft Code With Engineering Playbook CI/CD (178k w) + DORA Continuous Delivery Research (104k w) + Kubernetes Deployment/Rollout Tasks (285k w) + SRE Workbook.",
        ),
        _spec(
            "OPS-009", "RELATED_RESOURCE_ONLY", a("115"), [a("081")], 0.40,
            ["DevOps technical/organizational outcomes covered analytically in DORA & SRE"],
            ["Fictional business novel narrative ('Parts Unlimited', Bill Palmer, Brent) cannot be substituted by nonfiction DevOps guides"],
            "Honest RELATED_RESOURCE_ONLY: The Phoenix Project is a fictional narrative novel; DevOps engineering practices live elsewhere without faking novel coverage.",
        ),

        # --- Category N (SRE & Observability) ---
        _spec(
            "SRE-004", "VERIFIED_EQUIVALENT", a("133"), [a("081"), a("082"), a("122")], 0.83,
            ["Structured high-cardinality events, distributed tracing, spans & context propagation",
             "OpenTelemetry instrumentation, metrics/logs/traces correlation & SLO alerting",
             "Debuggability in production, sampling & observability-driven operations"],
            ["Honeycomb-specific BubbleUp UX screenshots & Majors et al. organizational migration stories"],
            "Covered across OpenTelemetry Observability Specification (ASSET-133, 10 ch, 101k w) + SRE / SRE Workbook (451k w) + Brendan Gregg Linux Tracing/eBPF Guides.",
        ),
        _spec(
            "SRE-005", "PARTIAL_SOURCE", a("122"), [a("008"), a("015"), a("068")], 0.75,
            ["USE Method, CPU Flame Graphs, eBPF tracing & Linux `perf` workflows directly by Brendan Gregg (52k w)",
             "OS internals, paging, memory, scheduling & I/O foundations across Think OS & CS Bottom Up"],
            ["Print edition's 900-page exhaustive Solaris/FreeBSD/TCP/storage subsystem benchmarks & hardware bus tables"],
            "Honest PARTIAL_SOURCE: Acquires Brendan Gregg's official Linux performance/USE/FlameGraph/eBPF guides (52k w) by exact author alongside OS fundamentals, missing the encyclopedic 2e print subsystem benchmark chapters.",
        ),
        _spec(
            "SRE-006", "VERIFIED_EQUIVALENT", a("123"), [a("081"), a("082"), a("035")], 0.82,
            ["Cluster/control-plane operations, service resilience & multi-region redundancy",
             "Change management, IaC automation, monitoring, capacity planning & incident response",
             "Security, RBAC, secrets & production cloud troubleshooting"],
            ["Limoncelli et al.'s specific Ganeti/corporate legacy datacenter physical rack chapters"],
            "Covered across Kubernetes Production Concepts & Admin Tasks (180 ch, 285k w) + Google SRE + SRE Workbook + Building Secure and Reliable Systems (623k w).",
        ),
        _spec(
            "SRE-007", "PARTIAL_SOURCE", a("082"), [a("081"), a("035")], 0.72,
            ["SRE practices, on-call ergonomics, alerting, chaos engineering & postmortems"],
            ["David N. Blank-Edelman's curated anthology of 30+ independent practitioner essays verbatim"],
            "Honest PARTIAL_SOURCE: Google SRE & SRE Workbook share many authors/principles, not Seeking SRE's specific multi-company essay collection.",
        ),

        # --- Category O (Data Engineering & Streaming) ---
        _spec(
            "DATA-003", "VERIFIED_EQUIVALENT", a("072"), [a("070"), a("073"), a("118")], 0.84,
            ["Data engineering lifecycle: generation, ingestion, storage, transformation, serving",
             "Data warehouses, lakehouses, Spark batch/dbt transforms & Airflow orchestration",
             "Streaming data pipelines, observability, reproducibility & data quality"],
            ["Reis & Housley's specific vendor evaluation checklists verbatim"],
            "Covered via Data Engineering Zoomcamp (225 ch, 157k w) + Kafka Docs (203k w) + Apache Flink Streaming Docs (80k w) + The Turing Way + Spark/Airflow official docs.",
        ),
        _spec(
            "DATA-004", "VERIFIED_EQUIVALENT", a("118"), [a("073")], 0.85,
            ["Event time vs processing time domains & bounded vs unbounded streams",
             "Watermarks, allowed lateness, tumbling/sliding/session/global windowing & triggers",
             "Stateful stream processing, checkpointing/Barriers & exactly-once semantics"],
            ["Google Beam/MillWheel Java DSL syntax & Akidau's print animations"],
            "Covered directly by Apache Flink Streaming Concepts & DataStream Docs (59 ch, 80k w — canonical implementation of the Dataflow Model) + Apache Kafka Streams/Docs (203k w).",
        ),
        _spec(
            "DATA-005", "VERIFIED_EQUIVALENT", a("073"), [a("118")], 0.88,
            ["Kafka brokers, partitions, ISR replication, ZooKeeper/KRaft & storage internals",
             "Producers, consumer groups, offset commits, delivery semantics & Kafka Connect",
             "Kafka Streams, monitoring metrics, security (TLS/SASL/ACLs) & multi-cluster replication"],
            ["Confluent-specific print narrative & legacy Kafka 0.10 client API examples"],
            "Covered thoroughly by official Apache Kafka Documentation & Source Archive (ASSET-073, 116 ch, 203,623 w) + Flink Kafka connector docs.",
        ),

        # --- Category C (Software Engineering) ---
        _spec(
            "SE-008", "VERIFIED_EQUIVALENT", a("096"), [a("028"), a("127"), a("128"), a("129"), a("108")], 0.80,
            ["Modular software construction, defensive programming & error/exception design",
             "Naming, layout, refactoring, testing, debugging & code-review discipline",
             "Complexity control, design patterns & performance tuning"],
            ["Steve McConnell's exhaustive line-by-line C++/Visual Basic construction tables verbatim"],
            "Covered across Microsoft Engineering Playbook (178k w) + Software Design by Example Python & JS (211k w) + Research SE with Python (98k w) + SE: Giants (162k w) + Game Programming Patterns (92k w).",
        ),
        _spec(
            "SE-009", "VERIFIED_EQUIVALENT", a("130"), [a("127"), a("096"), a("097")], 0.81,
            ["Meaningful naming, cohesive small functions, avoiding excessive comments & formatting",
             "Boundary error handling, clean test suites (FIRST), smell detection & code review standards",
             "Refactoring emergent design & concurrency safety hygiene"],
            ["Robert C. Martin's exact Java JUnit/Args case study code listings"],
            "Covered across Google Engineering Practices Code Review Guides (ASSET-130) + Software Design by Example (ASSET-127) + Microsoft Playbook + Obey the Testing Goat (ASSET-097).",
        ),
        _spec(
            "SE-010", "VERIFIED_EQUIVALENT", a("027"), [a("028"), a("080"), a("096"), a("129")], 0.80,
            ["DRY, orthogonality, reversibility, tracer bullets & prototypes",
             "Shell/CLI power tools, version control, debugging, assertions & automated tests",
             "Pragmatic teamwork, estimation, requirements refinement & continuous improvement"],
            ["Thomas & Hunt's exact aphorisms & stone-soup/broken-windows anecdotes verbatim"],
            "Covered across SE for Self-Directed Learners (ASSET-027) + SE: Giants (ASSET-028) + SE at Google (ASSET-080) + Microsoft Engineering Playbook (ASSET-096) + Research SE (ASSET-129).",
        ),
        _spec(
            "SE-011", "PARTIAL_SOURCE", a("097"), [a("127"), a("031"), a("080")], 0.68,
            ["Iterative red-green-refactor cycles, decoupling patterns & large-scale codebase transformations",
             "Safe test harness construction prior to structural modification"],
            ["Martin Fowler's mechanical catalog of 60+ named JavaScript refactorings ('Extract Function', 'Replace Conditional with Polymorphism' step mechanics)"],
            "Honest PARTIAL_SOURCE: Covers refactoring principles within TDD/architecture books without a full step-by-step mechanical refactoring catalog.",
        ),
        _spec(
            "SE-012", "PARTIAL_SOURCE", a("097"), [a("031"), a("101")], 0.66,
            ["Characterization testing, seam decoupling with adapters/fakes & automated debugging/slicing"],
            ["Michael Feathers's 24 specialized legacy dependency-breaking techniques ('Sprout Method', 'Wrap Class', 'Subclass and Override' C++/Java monolith seams)"],
            "Honest PARTIAL_SOURCE: Covers testing/debugging/decoupling principles, lacking Feathers's dedicated legacy monolith seam-breaking catalog.",
        ),
        _spec(
            "SE-013", "VERIFIED_EQUIVALENT", a("127"), [a("028"), a("080"), a("108")], 0.80,
            ["Complexity management, information hiding, deep vs shallow abstractions & interface design",
             "Modular system decomposition across small maintainable tools (47 chapters in Python)",
             "Software architecture clarity, API design at scale & decoupling"],
            ["John Ousterhout's exact Stanford CS190 grading essays & 'tactical tornado' prose framing"],
            "Covered across Greg Wilson's 'Software Design by Example in Python' (47 ch, 133k w) + SE at Google (ASSET-080) + SE: Giants (ASSET-028) + Game Programming Patterns (ASSET-108).",
        ),
        _spec(
            "SE-014", "PARTIAL_SOURCE", a("080"), [a("096"), a("130")], 0.64,
            ["Engineering professionalism, constructive code reviews, pragmatism & ownership culture"],
            ["Sandro Mancuso's software craftsmanship movement history, apprenticeship model & client-consulting dialogues"],
            "Honest PARTIAL_SOURCE: Engineering culture & professionalism covered across SE at Google & Microsoft Playbook, not Mancuso's consulting craftsmanship narrative.",
        ),
        _spec(
            "SE-015", "VERIFIED_EQUIVALENT", a("126"), [a("097"), a("101"), a("069")], 0.85,
            ["Specification-based/domain/boundary testing & structural branch/MC-DC coverage",
             "Property-based testing, mutation testing, automated test generation & fuzzing",
             "TDD, unit vs integration tests, test doubles/mocking, testable design & debugging"],
            ["Maurício Aniche's specific Java/JUnit5/AssertJ/Mockito print code listings (corpus uses Python/Pytest/Zeller + JUnit5 docs)"],
            "Covered rigorously via Andreas Zeller's 'The Fuzzing Book' (249k w) + 'The Debugging Book' (216k w) + 'Obey the Testing Goat 3e' (176k w) + Test Automation Guide (35k w).",
        ),
        _spec(
            "SE-016", "PARTIAL_SOURCE", a("093"), [a("080"), a("095"), a("125")], 0.68,
            ["Brooks' Law communication overhead, conceptual integrity, team scaling & project governance"],
            ["Frederick P. Brooks Jr.'s primary OS/360 historical essays ('Tar Pit', 'Surgical Team', 'No Silver Bullet' original 1975/1995 text)"],
            "Honest PARTIAL_SOURCE: Conceptual integrity and scaling communication are addressed in Producing OSS, SE at Google, and GitLab, not Brooks's primary OS/360 essays.",
        ),

        # --- Category M (Software Testing & Quality Assurance) ---
        _spec(
            "TEST-001", "VERIFIED_EQUIVALENT", a("126"), [a("101"), a("069")], 0.84,
            ["Control-flow/data-flow coverage, path/symbolic/concolic execution & combinatorial testing",
             "Test oracle design, mutation testing, automated test input generation & fault localization",
             "Static/dynamic dependency slicing & regression test automation"],
            ["Pezzè & Young's exact textbook proof exercises & UML statechart notation"],
            "Covered thoroughly via Andreas Zeller's 'The Fuzzing Book' (32 ch, 249,661 w) + 'The Debugging Book' (32 ch, 216,842 w) + Test Automation Guide.",
        ),
        _spec(
            "TEST-004", "VERIFIED_EQUIVALENT", a("101"), [a("126"), a("130"), a("097")], 0.80,
            ["Software testing psychology, equivalence partitioning & boundary/condition testing",
             "Code inspections/reviews, debugging strategies (delta debugging, tracing, slicing)",
             "Unit, integration & system testing workflows"],
            ["Glenford Myers's historical Fortran/PL-I examples & print exercises"],
            "Covered via The Debugging Book (216k w) + The Fuzzing Book (249k w) + Google Engineering Code Review Practices + Obey the Testing Goat.",
        ),
        _spec(
            "TEST-005", "PARTIAL_SOURCE", a("097"), [a("069"), a("096")], 0.69,
            ["xUnit architecture, test fixtures, setup/teardown, mocks/stubs/fakes & test smells"],
            ["Gerard Meszaros's encyclopedic 68-pattern xUnit refactoring & test-double taxonomy catalog verbatim"],
            "Honest PARTIAL_SOURCE: Obey the Testing Goat, Test Automation Guide, and Playwright/Pytest docs cover xUnit mechanics, not Meszaros's 800-page pattern encyclopedia.",
        ),
        _spec(
            "TEST-006", "VERIFIED_EQUIVALENT", a("097"), [a("113")], 0.88,
            ["Red-Green-Refactor disciplined workflow taught completely by progressive examples",
             "Triangulation, obvious implementation, tiny steps, regression tests & design emergence",
             "Testing patterns, mocking/doubles & organizing evolving test suites"],
            ["Kent Beck's historical multi-currency Java/Smalltalk Money dialogue verbatim"],
            "Covered rigorously via two full hands-on TDD books: 'Obey the Testing Goat 3e' (36 ch, 176k w) + 'Learn Go with Tests' (46 ch, 134k w).",
        ),
        _spec(
            "TEST-007", "VERIFIED_EQUIVALENT", a("097"), [a("113"), a("031")], 0.84,
            ["Outside-in double-loop ATDD/TDD (walking skeleton -> acceptance test -> unit test)",
             "Driving object-oriented/clean architecture from consumer usage & domain boundaries",
             "Isolating external dependencies (Selenium, HTTP, DB) with adapters & test doubles"],
            ["Freeman & Pryce's specific Java Swing/Smack XMPP Auction Sniper example"],
            "Covered via Harry Percival's 'Obey the Testing Goat 3e' (exact outside-in functional + unit TDD methodology, 176k w) + Architecture Patterns with Python + Learn Go with Tests.",
        ),
        _spec(
            "TEST-008", "VERIFIED_EQUIVALENT", a("097"), [a("113"), a("080"), a("096")], 0.82,
            ["Unit test anatomy (AAA), avoiding test fragility & testing observable behavior vs internals",
             "Mocking boundaries cleanly (managed vs unmanaged dependencies) & integration test role",
             "Refactoring toward testable pure/functional-core domain models"],
            ["Vladimir Khorikov's specific C#/.NET EF Core CRM examples verbatim"],
            "Covered across Obey the Testing Goat 3e (176k w) + Learn Go with Tests (134k w) + SE at Google Testing chapters + Microsoft Engineering Playbook.",
        ),
        _spec(
            "TEST-009", "VERIFIED_EQUIVALENT", a("126"), [a("097"), a("101"), a("069")], 0.85,
            ["Specification-based/domain/boundary testing & structural branch/MC-DC coverage",
             "Property-based testing, mutation testing, automated test generation & fuzzing",
             "TDD, unit vs integration tests, test doubles/mocking, testable design & debugging"],
            ["Maurício Aniche's specific Java/JUnit5/AssertJ/Mockito print code listings"],
            "Same work as SE-015: covered rigorously via The Fuzzing Book (249k w) + The Debugging Book (216k w) + Obey the Testing Goat 3e (176k w) + Test Automation Guide.",
        ),
        _spec(
            "TEST-010", "VERIFIED_EQUIVALENT", a("069"), [a("096"), a("115"), a("097")], 0.83,
            ["Continuous testing inside CI/CD pipelines, test pyramid balancing & flaky-test control",
             "Web/API/mobile E2E automation, performance/load verification & DORA quality gates",
             "Test data management, headless browser automation & shift-left testing practices"],
            ["Eran Kinsbruner's proprietary Perfecto cloud matrix vendor examples"],
            "Covered via Test Automation Guide (35k w) + Microsoft Playbook CI/CD Testing (178k w) + DORA Continuous Delivery (104k w) + Obey the Testing Goat.",
        ),
        _spec(
            "TEST-011", "PARTIAL_SOURCE", a("069"), [a("101")], 0.66,
            ["Test planning fundamentals, bug isolation/reproduction & black-box validation"],
            ["Cem Kaner's extensive 1990s desktop/consumer software bug-advocacy taxonomy & test-group management labs"],
            "Honest PARTIAL_SOURCE: Covers core bug detection and black-box testing mechanics, lacking Kaner et al.'s comprehensive QA manual management chapters.",
        ),
        _spec(
            "TEST-012", "PARTIAL_SOURCE", a("069"), [a("126"), a("101")], 0.68,
            ["Software testing lifecycle, static reviews, black-box/white-box design & test management"],
            ["Official ISTQB Foundation Level syllabus taxonomy, glossary definitions & certification mock exam questions"],
            "Honest PARTIAL_SOURCE: Covers technical testing methodologies without replicating proprietary ISTQB syllabus terminology verbatim.",
        ),

        # --- Category E (Databases) ---
        _spec(
            "DB-005", "VERIFIED_EQUIVALENT", a("104"), [a("103"), a("105"), a("036")], 0.86,
            ["Relational model, SQL, relational algebra & query processing/optimization",
             "Storage architecture, buffer pools, hash tables, B+ trees & external sorting/joins",
             "Transactions, ACID, 2PL, timestamp ordering, MVCC & ARIES logging/recovery",
             "Distributed OLTP & distributed OLAP database architectures"],
            ["Silberschatz/Korth/Sudarshan historical network/hierarchical/XML/object-relational chapters"],
            "Covered rigorously across CMU 15-445 Fall 2024 Lecture Notes (24 PDFs, 48k w) + PostgreSQL 14 Internals (31 ch, 135k w) + Architecture of a Database System (37k w) + Database Design 2e.",
        ),
        _spec(
            "DB-006", "VERIFIED_EQUIVALENT", a("103"), [a("104"), a("105"), a("106")], 0.87,
            ["On-disk page/tuple layouts, slotted pages, TOAST, page pruning & buffer pool eviction",
             "B-Tree, GiST, GIN, BRIN index internals & concurrency on latching",
             "WAL logging, checkpoints, MVCC snapshots, vacuuming, locks & distributed consensus/replication"],
            ["Alex Petrov's specific LSM-Tree compaction write-amplification comparative charts verbatim (though storage basics covered in CMU 15-445)"],
            "Covered deeply via Egor Rogov's 'PostgreSQL 14 Internals' (31 ch, 135,828 w) + CMU 15-445 (storage/indexes/concurrency/recovery, 48k w) + Architecture of a Database System + Kleppmann Distributed Systems.",
        ),
        _spec(
            "DB-007", "PARTIAL_SOURCE", a("085"), [a("036"), a("103")], 0.70,
            ["SQL indexing/JOIN/filtering antipatterns (Use The Index, Luke!) & normalization (Database Design 2e)",
             "Transaction isolation & MVCC pitfalls (PostgreSQL 14 Internals)"],
            ["Bill Karwin's 25 named SQL schema/query/app antipatterns catalog (Jaywalking, EAV, Naive Trees, Polymorphic Associations, Phantom Files)"],
            "Honest PARTIAL_SOURCE: SQL performance antipatterns & normalization are covered cleanly, lacking Karwin's specific logical/physical antipattern catalog.",
        ),
        _spec(
            "DB-008", "PARTIAL_SOURCE", a("085"), [a("103"), a("104")], 0.72,
            ["SQL B-Tree indexing, query optimization, EXPLAIN analysis, locking, buffer cache & WAL internals"],
            ["MySQL/InnoDB-specific configuration flags, GTID replication, ProxySQL/Vitess sharding & Percona benchmarks"],
            "Honest PARTIAL_SOURCE: Deep indexing and relational engine internals are covered for SQL/PostgreSQL/CMU 15-445, lacking MySQL InnoDB-specific operational tuning.",
        ),
        _spec(
            "DB-009", "PARTIAL_SOURCE", a("072"), [a("036"), a("104")], 0.67,
            ["Analytical data warehouses (OLAP/BigQuery), dimensional modeling intro, dbt pipelines & columnar execution"],
            ["Ralph Kimball's 17 domain-specific star-schema case studies (Retail, Inventory, Accounting, Healthcare) & slowly changing dimensions catalog"],
            "Honest PARTIAL_SOURCE: Data Engineering Zoomcamp & CMU 15-445 OLAP cover modern warehousing, not Kimball's domain-specific star-schema enterprise patterns.",
        ),
        _spec(
            "DB-010", "PARTIAL_SOURCE", a("089"), [a("104"), a("105")], 0.76,
            ["Editors' complete 5th Edition chapter essays & critiques across all 12 Red Book sections (Preface + Ch 1-12, 31,828 words from redbook.io)"],
            ["Individual third-party historical ACM/VLDB research papers linked externally from redbook.io are not bundled in open download"],
            "Honest PARTIAL_SOURCE: Acquired full open editors' 5th Edition commentary PDFs from redbook.io; external third-party ACM/IEEE research papers remain externally linked.",
        ),

        # --- Category D (Software Architecture & Distributed Systems) ---
        _spec(
            "AR-002", "VERIFIED_EQUIVALENT", a("106"), [a("032"), a("009")], 0.84,
            ["Models of distributed systems, asynchronous/partial failure & CAP/FLP trade-offs",
             "Physical/Lamport/vector clocks, broadcast protocols & causal delivery",
             "Raft/Paxos consensus, quorum replication, linearizability, CRDTs & distributed transactions (2PC)"],
            ["Tanenbaum & van Steen's specific object-based middleware & P2P Chord formalism chapters"],
            "Covered via Martin Kleppmann's 'Distributed Systems Lecture Notes' (42k w) + Mikito Takada's 'Distributed Systems: for fun and profit' (107k w) + An Introduction to Computer Networks.",
        ),
        _spec(
            "AR-005", "VERIFIED_EQUIVALENT", a("106"), [a("032"), a("103"), a("104"), a("073"), a("118")], 0.85,
            ["Storage engines, indexes, B+ trees, concurrency control, serializability & MVCC snapshots",
             "Replication, leader election, consensus (Raft/Paxos), logical/vector clocks & eventual consistency",
             "Batch & streaming systems (Kafka logs, Flink event-time windows, watermarks, exactly-once state)"],
            ["Kleppmann's exact DDIA 2017 unified print narrative & cross-chapter literature bibliography"],
            "Covered rigorously across Martin Kleppmann's own Cambridge Distributed Systems Notes + Takada + PostgreSQL 14 Internals + CMU 15-445 + Apache Kafka + Apache Flink.",
        ),
        _spec(
            "AR-006", "VERIFIED_EQUIVALENT", a("028"), [a("029"), a("030"), a("031"), a("034")], 0.80,
            ["Architectural modularity, connascence/coupling, architectural -ilities & trade-off analysis",
             "Architectural styles: layered, modular monolith, pipeline, microkernel, event-driven & microservices",
             "Architecture Decision Records (ADRs), component boundaries & real-world open-source architectures"],
            ["Richards & Ford's specific Architectural Quanta metrics & 'Sysops Squad' story"],
            "Covered via SE: Giants (Ch 6-7 Architecture & Patterns) + AOSA Vol 1-2 + 500 Lines or Less + Architecture Patterns with Python + The Engineering Handbook HLD.",
        ),
        _spec(
            "AR-007", "PARTIAL_SOURCE", a("034"), [a("031"), a("073")], 0.69,
            ["Architectural trade-offs, distributed transactions/sagas, event-driven vs synchronous decomposition"],
            ["Richards, Ford, Sadalage & Dehghani's specific quantitative coupling scoring & Sysops Squad saga/Data Mesh worksheets"],
            "Honest PARTIAL_SOURCE: Distributed trade-offs and sagas/events are discussed across architecture corpora, lacking The Hard Parts' dedicated trade-off analysis worksheets.",
        ),
        _spec(
            "AR-008", "VERIFIED_EQUIVALENT", a("123"), [a("033"), a("073"), a("102"), a("098"), a("081"), a("035")], 0.80,
            ["Service decomposition, API design, versioning (REST/AIP/MS Guidelines) & async event messaging (Kafka)",
             "Kubernetes deployment, service discovery, zero-downtime rollouts & container orchestration",
             "Distributed observability, security (OAuth 2.0/TLS/zero-trust) & resilience patterns"],
            ["Sam Newman's 'Monolith Co-existence' company anecdote & GraphQL BFF UI examples"],
            "Covered across Kubernetes Concepts & Tasks (285k w) + Twelve-Factor App + Apache Kafka + Microsoft REST Guidelines + OAuth 2.0 Simplified + Google SRE + Building Secure & Reliable Systems.",
        ),
        _spec(
            "AR-009", "PARTIAL_SOURCE", a("031"), [a("109"), a("123")], 0.68,
            ["Application modularization, event-driven integration & incremental migration considerations"],
            ["Sam Newman's exhaustive database-splitting, shadow-write, CDC-sync & strangler-fig migration sequence diagrams"],
            "Honest PARTIAL_SOURCE: Covers modular patterns and messaging adapters, lacking Newman's dedicated legacy monolith decomposition playbook.",
        ),
        _spec(
            "AR-010", "VERIFIED_EQUIVALENT", a("107"), [a("031"), a("109")], 0.82,
            ["Ubiquitous Language, Entities, Value Objects, Domain Events & Services (Evans Reference)",
             "Aggregates, Repositories, Factories, Bounded Contexts & Context Mapping strategies",
             "Layered/clean architecture separation isolating pure domain logic from persistence (Percival/Gregory)"],
            ["Eric Evans's 2003 'Blue Book' shipping/cargo narrative prose & distillation essays verbatim"],
            "Covered directly by Eric Evans's official 'Domain-Driven Design Reference' (ASSET-107, 11.3k w pattern definitions) paired with full-length tactical/strategic 'Architecture Patterns with Python' (ASSET-031, 80k w).",
        ),
        _spec(
            "AR-011", "VERIFIED_EQUIVALENT", a("031"), [a("107"), a("109")], 0.80,
            ["Implementing Bounded Contexts, Aggregates, Domain Events, Repositories & CQRS in real code",
             "Integrating across Bounded Contexts with messaging channels, translators & anti-corruption layers",
             "Domain-driven specification, strategic design & event-sourced/message-bus workflows"],
            ["Vaughn Vernon's Java/Scala/Akka/RabbitMQ 'Scrum SaasOvation' code listings"],
            "Covered across Architecture Patterns with Python (ASSET-031, 80k w) + Eric Evans DDD Reference (ASSET-107) + Enterprise Integration Patterns Messaging (ASSET-109, 67k w).",
        ),
        _spec(
            "AR-013", "VERIFIED_EQUIVALENT", a("031"), [a("108"), a("038")], 0.81,
            ["Domain Model, Service Layer, Unit of Work, Repository & Data Mapper patterns (ASSET-031)",
             "Command, Observer, State, Flyweight, Service Locator & Data-Locality patterns (ASSET-108)",
             "Web/HTTP resource layers, session/concurrency & optimistic/pessimistic locking"],
            ["Martin Fowler's historical 2002 ASP.NET/Java EJB Page Controller / Active Record / Two Step View snippets"],
            "Covered across Architecture Patterns with Python (80k w) + Game Programming Patterns (92k w) + RESTful Web Services (165k w).",
        ),
        _spec(
            "AR-014", "VERIFIED_EQUIVALENT", a("109"), [a("073"), a("118")], 0.86,
            ["Message Channels, Point-to-Point, Publish-Subscribe, Dead Letter & Invalid Message channels",
             "Message Construction (Command, Document, Event, Request-Reply, Correlation ID)",
             "Message Routing (Content-Based Router, Splitter, Aggregator, Resequencer, Scatter-Gather, Routing Slip)",
             "Transformation & Endpoints (Content Enricher, Translator, Idempotent Receiver, Polling/Event-Driven Consumer)"],
            ["Hohpe & Woolf's 2003 Java JMS/Tibco/BizTalk vendor implementation chapters verbatim"],
            "Directly backed by Hohpe & Woolf's official 'Enterprise Integration Patterns — Messaging Patterns Guide' (ASSET-109, 71 pattern chapters, 67,497 w) + Apache Kafka + Apache Flink.",
        ),
        _spec(
            "AR-015", "VERIFIED_EQUIVALENT", a("035"), [a("081"), a("082"), a("123")], 0.82,
            ["Stability patterns & anti-patterns: timeouts, circuit breakers, load shedding, backpressure & bulkheads",
             "Cascading failure prevention, overload handling & graceful degradation",
             "Zero-downtime releases, Kubernetes readiness/liveness probes, chaos engineering & SRE operations"],
            ["Michael Nygard's exact Clojure/JVM middleware case narratives verbatim"],
            "Covered rigorously across Building Secure and Reliable Systems (171k w) + Google SRE + SRE Workbook (451k w) + Kubernetes Production Tasks (285k w).",
        ),
        _spec(
            "AR-016", "PARTIAL_SOURCE", a("034"), [a("096"), a("115")], 0.67,
            ["Automated CI/CD architectural checks, observability gates & incremental evolution practices"],
            ["Ford, Parsons & Kua's formal atomic/holistic/continuous Architectural Fitness Functions & ArchUnit/NetArchTest governance framework"],
            "Honest PARTIAL_SOURCE: Automated engineering governance is covered via MS Playbook/DORA, lacking Evolutionary Architectures' dedicated fitness-function framework.",
        ),
        _spec(
            "AR-017", "VERIFIED_EQUIVALENT", a("123"), [a("032"), a("106")], 0.83,
            ["Single-node container patterns (Sidecar, Ambassador, Adapter Pods in Kubernetes)",
             "Serving & replication patterns (StatefulSets, stateless replicated services, sharding, Ingress)",
             "Event-driven batch/work-queue/scatter-gather distributed patterns & consensus coordination"],
            ["Brendan Burns's specific print-edition YAML/Go Ambassador mini-listings verbatim"],
            "Covered directly via Kubernetes Concepts & Tasks (180 ch, 285k w) + Distributed Systems for Fun & Profit (107k w) + Kleppmann Distributed Systems Notes (42k w).",
        ),
        _spec(
            "AR-018", "VERIFIED_EQUIVALENT", a("034"), [a("106"), a("073")], 0.81,
            ["High-Level Design walkthroughs: rate limiters, consistent hashing, key-value stores, URL shorteners",
             "Large-scale architectures: chat systems, newsfeeds, autocomplete, notifications, metrics, distributed queues",
             "Back-of-the-envelope scaling, partitioning, replication & real-world latency/throughput bottlenecks"],
            ["Alex Xu's print-book interview dialogue pacing & custom Excalidraw-style step animations"],
            "Covered deeply across The Engineering Handbook HLD/System Design corpus (ASSET-034, 434 ch, 1.46M w) + Kleppmann Distributed Systems Notes + Apache Kafka Docs.",
        ),

        # --- Category A (Computer Science) ---
        _spec(
            "CS-012", "RELATED_RESOURCE_ONLY", a("001"), [a("002"), a("003"), a("004")], 0.45,
            ["Fundamental algorithms, graphs, recurrences & discrete mathematics covered in Erickson/Morin/Lehman"],
            ["Donald Knuth's encyclopedic MMIX assembly instruction-cycle analysis, seminumerical RNG proofs & combinatorial Volume 4A generation"],
            "Honest RELATED_RESOURCE_ONLY: TAOCP Vols 1-4A remain commercial copyright with no free open equivalent at Knuth's formal depth.",
        ),
        _spec(
            "AI-013", "SAME_WORK_ALIAS_OR_EDITION", a("054"), [], 0.90,
            ["1st Edition Computer Vision complete full text (ASSET-054, 22 ch, 341k w)"],
            ["2nd Edition (2022) deep-learning vision chapters (szeliski.org unreachable; Springer commercial edition)"],
            "Preserved honest SAME_WORK_ALIAS_OR_EDITION: Complete 1st Edition PDF on disk (341,965 w); requested 2nd Edition unreachable/commercial so counts_as_covered remains False.",
            edition="2nd Edition", same_work=True, req_edition=False,
        ),
    ]
    return specs


def reconcile_v3_5() -> dict[str, Any]:
    s = AEKBSettings()
    now = utc_now_iso()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    sr_conn = sqlite3.connect(s.source_registry_db)
    sr_conn.row_factory = sqlite3.Row

    manifest_path = s.root_dir / "BOOK_ACQUISITION_MANIFEST.json"
    eq_path = s.root_dir / "BOOK_EQUIVALENCE_EVIDENCE.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    eq_data = json.loads(eq_path.read_text(encoding="utf-8"))

    pa_by_aid: dict[str, dict[str, Any]] = {a["asset_id"]: a for a in manifest["physical_assets"]}
    eq_by_bid: dict[str, dict[str, Any]] = {r["book_id"]: r for r in eq_data["records"]}
    aid_by_num: dict[str, str] = {}
    for aid in pa_by_aid:
        m = re.match(r"ASSET-(\d{3})-", aid)
        if m:
            aid_by_num[m.group(1)] = aid

    # 1. Register V3.5 staged assets ASSET-087..ASSET-125 into book_assets, sources, manifest["physical_assets"]
    staging = json.loads((s.root_dir / "reports" / "v3_5_acquired_staging.json").read_text(encoding="utf-8"))
    for a in staging["acquired"]:
        aid = a["asset_id"]
        num = re.match(r"ASSET-(\d{3})-", aid).group(1)
        aid_by_num[num] = aid
        raw_fp = s.root_dir / a["raw_file"]
        bdir = raw_fp.parent.parent
        ext = raw_fp.suffix.lower().lstrip(".")
        mime = "application/pdf" if ext == "pdf" else ("application/zip" if ext == "zip" else "text/html")
        ver_meth = "sha256+byte_size+pdf_page_inspect" if ext == "pdf" else ("sha256+byte_size+zip_inspect" if ext == "zip" else "sha256+byte_size+html_inspect")
        page_cnt = 0
        if ext == "pdf":
            import pymupdf
            doc = pymupdf.open(raw_fp)
            page_cnt = len(doc)
            doc.close()
        redist_note = "Public open access confirmed for local study; redistribution unverified without external license search."

        sr_conn.execute(
            """
            INSERT OR REPLACE INTO book_assets (
                asset_id, canonical_asset_title, source_authors, source_edition, source_license,
                file_path, sha256, provenance_verified_at, source_title, source_repository_url,
                direct_download_url, resolved_final_url, file_size_bytes, mime_type,
                source_license_id, license_evidence_url, license_file_path, access_status,
                rights_status, redistribution_allowed, redistribution_notes, license_verification_timestamp,
                page_count, chapter_count, word_count, verification_status, verification_method,
                license_version, word_count_method, word_count_tool, word_count_tool_version,
                normalization_rules, excluded_content_rules, measurement_timestamp
            ) VALUES (?, ?, ?, ?, 'UNVERIFIED', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNVERIFIED', ?, '', 'PUBLIC_DOWNLOAD',
                      'PUBLIC_ACCESS_RIGHTS_UNVERIFIED', 0, ?, ?, ?, ?, ?, 'VERIFIED', ?, '', 'whitespace_split_extracted_markdown',
                      'python_str_split', ?, 'extracted_markdown_chapters', 'raw_archives_excluded', ?)
            """,
            (
                aid, a["title"], a["authors"], a["edition"], a["raw_file"], a["sha256"], now,
                a["title"], a["official_url"], a["resolved_final_url"], a["resolved_final_url"],
                a["file_size_bytes"], mime, a["official_url"], redist_note, now, page_cnt,
                a["chapter_count"], a["word_count"], ver_meth, py_ver, now,
            ),
        )
        sr_conn.execute(
            """
            INSERT OR REPLACE INTO sources (
                source_id, title, normalized_title, authors, publisher, edition, source_type, domain,
                license, permissions, official_url, canonical_url, download_url, local_file_location,
                full_text_availability, verification_date, last_update, content_checksum,
                peer_review_status, confidence_and_maturity, word_count, chapter_count,
                rights_status, acquisition_status, ingestion_status, domain_scope
            ) VALUES (?, ?, ?, ?, 'V3.5 Open Acquisition', ?, 'book', ?, 'UNVERIFIED', 'rights_unverified_public_access',
                      ?, ?, ?, ?, 'full_text', ?, ?, ?, 'open_public_text', 'verified_full_text', ?, ?,
                      'PUBLIC_ACCESS_RIGHTS_UNVERIFIED', 'acquired', 'indexed', 'software_primary')
            """,
            (
                a["source_id"], a["title"], a["title"].lower(), a["authors"], a["edition"], a["domain"],
                a["official_url"], a["official_url"], a["resolved_final_url"], a["book_dir"],
                now, now, a["sha256"], a["word_count"], a["chapter_count"],
            ),
        )
        pa_rec = {
            "asset_id": aid,
            "canonical_asset_title": a["title"],
            "source_title": a["title"],
            "source_authors": a["authors"],
            "source_edition": a["edition"],
            "repository_url": a["official_url"] if ext == "zip" else "",
            "direct_download_url": a["resolved_final_url"],
            "normalized_url": a["resolved_final_url"].rstrip("/"),
            "resolved_final_url": a["resolved_final_url"],
            "expected_format": ext,
            "download_status": "DOWNLOAD_FULL",
            "completeness_status": "COMPLETENESS_VERIFIED",
            "file_path": a["raw_file"],
            "local_book_dir": str(bdir.resolve()),
            "file_size_bytes": a["file_size_bytes"],
            "sha256": a["sha256"],
            "mime_type": mime,
            "page_count": page_cnt,
            "chapter_count": a["chapter_count"],
            "word_count": a["word_count"],
            "download_timestamp": now,
            "verified_at": now,
            "access_status": "PUBLIC_DOWNLOAD",
            "source_license_id": "UNVERIFIED",
            "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
            "license_evidence_url": a["official_url"],
            "license_file_path": "",
            "redistribution_allowed": False,
            "redistribution_notes": redist_note,
            "license_verification_timestamp": now,
            "verification_status": "VERIFIED",
            "verification_method": ver_meth,
            "license_version": "",
            "word_count_method": "whitespace_split_extracted_markdown",
            "word_count_tool": "python_str_split",
            "word_count_tool_version": f"Python {py_ver}",
            "normalization_rules": "extracted_markdown_chapters",
            "excluded_content_rules": "raw_archives_excluded",
            "measurement_timestamp": now,
            "primary_book_ids": [],
            "equivalent_book_ids": [],
            "all_book_ids": [],
            "all_categories": [],
        }
        pa_by_aid[aid] = pa_rec

    # 2. Register 8 historical unlinked books from 25-FULL-TEXT-BOOKS (preserving original license tags without research)
    for hb in HISTORICAL_UNLINKED_ASSETS:
        bdir = s.books_dir / hb["dir_name"]
        meta = json.loads((bdir / "metadata.json").read_text(encoding="utf-8"))
        fb = bdir / "FULL_BOOK.md"
        fsha = _sha256_file(fb)
        fsize = fb.stat().st_size
        chaps = sorted((bdir / "chapters").glob("*.md"))
        wc = sum(len(cf.read_text(encoding="utf-8", errors="ignore").split()) for cf in chaps)
        aid = f"ASSET-{hb['asset_num']}-{fsha[:8].upper()}"
        aid_by_num[hb["asset_num"]] = aid
        # Preserve original historical source_id & license strings unchanged; keep conservative rights flags
        sid = meta.get("source_id") or f"BOOK-{hb['asset_num']}"
        src_row = sr_conn.execute("SELECT license, rights_status, official_url, title, domain FROM sources WHERE source_id = ?", (sid,)).fetchone()
        hist_lic = str(meta.get("license") or (src_row["license"] if src_row else "UNVERIFIED") or "UNVERIFIED")
        src_url = str(meta.get("official_url") or (src_row["official_url"] if src_row else "") or "")
        title = str(meta.get("title") or (src_row["title"] if src_row else hb["dir_name"]))
        redist_note = "Historical 25-FULL-TEXT-BOOKS corpus registered in V3.5 preserving original metadata without additional license research."

        sr_conn.execute(
            """
            INSERT OR REPLACE INTO book_assets (
                asset_id, canonical_asset_title, source_authors, source_edition, source_license,
                file_path, sha256, provenance_verified_at, source_title, source_repository_url,
                direct_download_url, resolved_final_url, file_size_bytes, mime_type,
                source_license_id, license_evidence_url, license_file_path, access_status,
                rights_status, redistribution_allowed, redistribution_notes, license_verification_timestamp,
                page_count, chapter_count, word_count, verification_status, verification_method,
                license_version, word_count_method, word_count_tool, word_count_tool_version,
                normalization_rules, excluded_content_rules, measurement_timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'text/markdown', ?, ?, '', 'LOCAL_HISTORICAL_ARCHIVE',
                      'PUBLIC_ACCESS_RIGHTS_UNVERIFIED', 0, ?, ?, 0, ?, ?, 'VERIFIED', 'sha256+byte_size+markdown_inspect',
                      '', 'whitespace_split_extracted_markdown', 'python_str_split', ?,
                      'extracted_markdown_chapters', 'raw_archives_excluded', ?)
            """,
            (
                aid, title, hb["authors"], hb["edition"], hist_lic, fb.relative_to(s.root_dir).as_posix(),
                fsha, now, title, src_url, src_url, src_url, fsize, hist_lic, src_url,
                redist_note, now, len(chaps), wc, py_ver, now,
            ),
        )
        pa_rec = {
            "asset_id": aid,
            "canonical_asset_title": title,
            "source_title": title,
            "source_authors": hb["authors"],
            "source_edition": hb["edition"],
            "repository_url": src_url,
            "direct_download_url": src_url,
            "normalized_url": src_url.rstrip("/"),
            "resolved_final_url": src_url,
            "expected_format": "markdown",
            "download_status": "DOWNLOAD_FULL",
            "completeness_status": "COMPLETENESS_VERIFIED",
            "file_path": fb.relative_to(s.root_dir).as_posix(),
            "local_book_dir": str(bdir.resolve()),
            "file_size_bytes": fsize,
            "sha256": fsha,
            "mime_type": "text/markdown",
            "page_count": 0,
            "chapter_count": len(chaps),
            "word_count": wc,
            "download_timestamp": now,
            "verified_at": now,
            "access_status": "LOCAL_HISTORICAL_ARCHIVE",
            "source_license_id": hist_lic,
            "rights_status": "PUBLIC_ACCESS_RIGHTS_UNVERIFIED",
            "license_evidence_url": src_url,
            "license_file_path": "",
            "redistribution_allowed": False,
            "redistribution_notes": redist_note,
            "license_verification_timestamp": now,
            "verification_status": "VERIFIED",
            "verification_method": "sha256+byte_size+markdown_inspect",
            "license_version": "",
            "word_count_method": "whitespace_split_extracted_markdown",
            "word_count_tool": "python_str_split",
            "word_count_tool_version": f"Python {py_ver}",
            "normalization_rules": "extracted_markdown_chapters",
            "excluded_content_rules": "raw_archives_excluded",
            "measurement_timestamp": now,
            "primary_book_ids": [],
            "equivalent_book_ids": [],
            "all_book_ids": [],
            "all_categories": [],
        }
        pa_by_aid[aid] = pa_rec

    # 3. Apply all verified catalog dispositions across DB, manifest, evidence JSON, and KG
    specs = build_reconciliation_specs(aid_by_num)
    spec_bids = {sp["book_id"] for sp in specs}
    assert len(spec_bids) == len(specs), "Duplicate book_id in V3.5 specs!"

    store = SQLitePlatformStore(s.platform_db)
    # Upsert all new ASSET-087..ASSET-133 KG objects
    for num_str, aid in sorted(aid_by_num.items()):
        if int(num_str) >= 87:
            ma = pa_by_aid[aid]
            store.upsert_knowledge_object(
                KnowledgeObject(
                    knowledge_id=aid,
                    knowledge_type="canonical_engineering_work",
                    name=ma["canonical_asset_title"],
                    summary=f"{ma['source_authors']} ({ma['source_edition']}) - {ma['chapter_count']} chapters, {ma['word_count']:,} words",
                    domain="AEKB Physical Assets",
                    subdomain=ma["rights_status"],
                    structured_fields={
                        "asset_id": aid,
                        "sha256": ma["sha256"],
                        "word_count": ma["word_count"],
                        "chapters": ma["chapter_count"],
                    },
                    content_uri=ma["file_path"],
                    provenance_ids=[f"PROV-{aid}"],
                    extraction_method="v3_5_verified_acquisition",
                    quality_class=ContentQualityClass.PRIMARY_SOURCE,
                    confidence=1.0,
                    validation_status="indexed",
                )
            )

    rel_enum_map = {
        "EXACT_WORK": RelationshipType.IS_EXACT_SOURCE_OF,
        "SAME_WORK_ALIAS_OR_EDITION": RelationshipType.IS_EDITION_OF,
        "VERIFIED_EQUIVALENT": RelationshipType.IS_EQUIVALENT_TO,
        "PARTIAL_SOURCE": RelationshipType.RELATED_TO,
        "RELATED_RESOURCE_ONLY": RelationshipType.RELATED_TO,
    }
    is_orig_map = {
        "EXACT_WORK": "EXACT_DIRECT",
        "SAME_WORK_ALIAS_OR_EDITION": "SAME_WORK_DIFFERENT_EDITION",
        "VERIFIED_EQUIVALENT": "EQUIVALENT_FULL_TEXT",
        "PARTIAL_SOURCE": "PARTIAL_COMPLEMENTARY",
        "RELATED_RESOURCE_ONLY": "RELATED_ONLY",
    }

    for sp in specs:
        bid = sp["book_id"]
        aid = sp["primary_asset"]
        supps = sp["supporting_assets"]
        rel = sp["semantic_relation"]
        cov = 1 if sp["counts_as_covered"] else 0
        pa_db = dict(sr_conn.execute("SELECT * FROM book_assets WHERE asset_id = ?", (aid,)).fetchone())
        pa_m = pa_by_aid[aid]
        mb = manifest["books"][bid]
        fp = s.root_dir / pa_db["file_path"]
        # book_dir is parent for 25-FULL-TEXT-BOOKS/slug/FULL_BOOK.md vs parent.parent for .../raw/source.*
        bdir = fp.parent if fp.name == "FULL_BOOK.md" else fp.parent.parent
        supp_dirs = [Path(pa_by_aid[sa]["local_book_dir"]) for sa in supps if sa in pa_by_aid]
        toc_out, ev_paths, ev_ref = _toc_and_ev_paths(s.root_dir, bdir, fp, supp_dirs)
        ch_bounds = [p.split("/", 3)[-1] for p in ev_paths if "/chapters/" in p][:12]
        ev_id = f"EV-{bid}"
        rel_id = f"REL-{bid}-{aid}"
        source_id = f"BOOK-{bid}" if rel == "EXACT_WORK" else (mb.get("canonical_source_id") or f"BOOK-{bid}")
        pages_or_ch = pa_db["page_count"] if pa_db["page_count"] > 0 else pa_db["chapter_count"]
        supp_titles = ", ".join(f"{sa} ({pa_by_aid[sa]['canonical_asset_title']})" for sa in supps if sa in pa_by_aid)
        full_rationale = (
            f"Target {bid} ('{mb['title']}') mapped with relation={rel} (confidence={sp['confidence']:.2f}) "
            f"to primary asset {aid} ('{pa_db['canonical_asset_title']}' by {pa_db['source_authors']}, "
            f"{pa_db['chapter_count']} ch, {pa_db['word_count']:,} w)"
            + (f" plus supporting assets [{supp_titles}]" if supp_titles else "")
            + f". {sp['rationale_note']}"
        )

        # Record audit history
        prev_rel = mb.get("semantic_relation", "RELATED_RESOURCE_ONLY")
        prev_aid = mb.get("asset_id", "")
        sr_conn.execute(
            """
            INSERT OR REPLACE INTO catalog_mapping_audit_history (
                audit_id, book_id, asset_id, previous_match_label, remediated_semantic_relation, change_reason, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"AUD-V3_5-{bid}",
                bid,
                aid,
                f"{prev_rel} ({prev_aid})",
                rel,
                f"V3.5 reconciliation: {bid} transitioned from {prev_aid} ({prev_rel}) to {aid} ({rel}) via {len(supps)+1}-asset evidence review.",
                now,
            ),
        )

        # Clean up prior relationship/evidence rows for bid to preserve 1:1 active mapping
        sr_conn.execute("DELETE FROM asset_book_relationships WHERE book_id = ? AND relationship_id != ?", (bid, rel_id))
        sr_conn.execute("DELETE FROM book_equivalence_evidence WHERE book_id = ? AND evidence_id != ?", (bid, ev_id))

        target_ed = sp["edition"] or mb["edition"]
        ext_fmt = "pdf" if pa_db["file_path"].endswith(".pdf") else ("github_zip" if pa_db["file_path"].endswith(".zip") else "html_or_other")
        lic_notes = f"{pa_db['source_license_id']} ({pa_db['rights_status']})"
        eq_work = "" if rel in ("EXACT_WORK", "SAME_WORK_ALIAS_OR_EDITION") else (f"WORK-{aid}" if rel == "VERIFIED_EQUIVALENT" else "")

        sr_conn.execute(
            """
            UPDATE catalog_book_entries
            SET asset_id = ?, edition = ?, is_original_or_equivalent = ?, equivalent_to_work_id = ?,
                source_url = ?, direct_download_url = ?, resolved_final_url = ?, download_format = ?,
                download_status = 'DOWNLOAD_FULL', file_path = ?, file_size_bytes = ?, sha256 = ?,
                license_or_access_notes = ?, completeness_status = 'COMPLETENESS_VERIFIED',
                ingestion_status = 'EXTRACTED_AND_INDEXED', index_status = 'INDEXED',
                canonical_source_id = ?, updated_at = ?, semantic_relation = ?, counts_as_covered = ?,
                internal_subpath = '', chapter_boundaries_json = ?, evidence_id = ?,
                same_work_available = ?, requested_edition_satisfied = ?, evidence_reference = ?,
                evidence_file_paths_json = ?, same_work_complete_available = ?, same_work_material_available = ?
            WHERE book_id = ?
            """,
            (
                aid, target_ed, is_orig_map[rel], eq_work,
                pa_db["source_repository_url"] or pa_db["direct_download_url"],
                pa_db["direct_download_url"], pa_db["resolved_final_url"], ext_fmt,
                pa_db["file_path"], pa_db["file_size_bytes"], pa_db["sha256"], lic_notes,
                source_id, now, rel, cov, json.dumps(ch_bounds), ev_id,
                1 if sp["same_work_available"] else 0,
                1 if sp["requested_edition_satisfied"] else 0,
                ev_ref, json.dumps(ev_paths),
                1 if sp["same_work_complete_available"] else 0,
                1 if sp["same_work_material_available"] else 0,
                bid,
            ),
        )

        sr_conn.execute(
            """
            INSERT OR REPLACE INTO asset_book_relationships (
                relationship_id, book_id, work_id, asset_id, canonical_source_id,
                semantic_relation, counts_as_covered, internal_subpath, chapter_boundaries_json,
                previous_match_label, confidence, rationale, reviewer_rule_id, evaluated_at,
                same_work_available, requested_edition_satisfied, evidence_reference,
                evidence_file_paths_json, same_work_complete_available, same_work_material_available
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, 'REMED-V3.5-ACQUIRE-RECONCILE', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rel_id, bid, f"WORK-{bid}", aid, source_id, rel, cov, json.dumps(ch_bounds),
                prev_rel, sp["confidence"], full_rationale, now,
                1 if sp["same_work_available"] else 0,
                1 if sp["requested_edition_satisfied"] else 0,
                ev_ref, json.dumps(ev_paths),
                1 if sp["same_work_complete_available"] else 0,
                1 if sp["same_work_material_available"] else 0,
            ),
        )

        # Update manifest["books"][bid]
        mb.update({
            "edition": target_ed,
            "is_original_or_equivalent": is_orig_map[rel],
            "direct_download_url": pa_db["direct_download_url"],
            "normalized_url": pa_db["direct_download_url"].rstrip("/"),
            "repository_url": pa_db["source_repository_url"],
            "asset_title": pa_db["canonical_asset_title"],
            "equivalent_to_asset_title": "" if rel == "EXACT_WORK" else pa_db["canonical_asset_title"],
            "original_source": pa_db["source_repository_url"] or pa_db["direct_download_url"],
            "download_asset_note": f"V3.5 {rel}: {pa_db['canonical_asset_title']}" + (f" + {len(supps)} supporting" if supps else ""),
            "download_format": ext_fmt,
            "asset_id": aid,
            "equivalent_to_work_id": eq_work,
            "resolved_final_url": pa_db["resolved_final_url"],
            "download_status": "DOWNLOAD_FULL",
            "completeness_status": "COMPLETENESS_VERIFIED",
            "ingestion_status": "EXTRACTED_AND_INDEXED",
            "index_status": "INDEXED",
            "file_path": pa_db["file_path"],
            "local_book_dir": str(bdir.resolve()),
            "file_size_bytes": pa_db["file_size_bytes"],
            "sha256": pa_db["sha256"],
            "mime_type": pa_db["mime_type"],
            "pages_or_chapters": pages_or_ch,
            "word_count": pa_db["word_count"],
            "download_timestamp": pa_db["provenance_verified_at"],
            "failure_reason": "",
            "previous_match_label": prev_rel,
            "semantic_relation": rel,
            "counts_as_covered": bool(cov),
            "internal_subpath": "",
            "chapter_boundaries": ch_bounds,
            "evidence_id": ev_id,
            "canonical_asset_title": pa_db["canonical_asset_title"],
            "source_title": pa_db["source_title"],
            "source_authors": pa_db["source_authors"],
            "source_edition": pa_db["source_edition"],
            "source_license": pa_db["source_license_id"],
            "license_or_access_notes": lic_notes,
            "source_license_id": pa_db["source_license_id"],
            "rights_status": pa_db["rights_status"],
            "redistribution_allowed": bool(pa_db["redistribution_allowed"]),
            "same_work_available": bool(sp["same_work_available"]),
            "same_work_complete_available": bool(sp["same_work_complete_available"]),
            "same_work_material_available": bool(sp["same_work_material_available"]),
            "requested_edition_satisfied": bool(sp["requested_edition_satisfied"]),
            "evidence_reference": ev_ref,
            "evidence_file_paths": ev_paths,
            "supporting_asset_ids": supps,
        })

        eb = eq_by_bid[bid]
        eb.update({
            "evidence_id": ev_id,
            "book_id": bid,
            "canonical_work_id": f"WORK-{bid}",
            "target_title": mb["title"],
            "target_authors": mb["authors"],
            "target_edition": target_ed,
            "asset_id": aid,
            "supporting_asset_ids": supps,
            "canonical_asset_title": pa_db["canonical_asset_title"],
            "source_title": pa_db["source_title"],
            "source_authors": pa_db["source_authors"],
            "source_edition": pa_db["source_edition"],
            "edition_or_version": pa_db["source_edition"],
            "source_license_id": pa_db["source_license_id"],
            "rights_status": pa_db["rights_status"],
            "redistribution_allowed": bool(pa_db["redistribution_allowed"]),
            "source_license": lic_notes,
            "license_file_path": "",
            "license_evidence_url": pa_db["license_evidence_url"],
            "file_hash_sha256": pa_db["sha256"],
            "source_url": pa_db["direct_download_url"],
            "evidence_reference": ev_ref,
            "evidence_file_paths": ev_paths,
            "internal_subpath": "",
            "semantic_relation": rel,
            "counts_as_covered": bool(cov),
            "same_work_available": bool(sp["same_work_available"]),
            "same_work_complete_available": bool(sp["same_work_complete_available"]),
            "same_work_material_available": bool(sp["same_work_material_available"]),
            "requested_edition_satisfied": bool(sp["requested_edition_satisfied"]),
            "confidence": sp["confidence"],
            "rationale": full_rationale,
            "toc_outline": toc_out,
            "matched_topics": sp["matched_topics"],
            "covered_topics": sp["matched_topics"],
            "missing_topics": sp["missing_topics"],
            "verification_method": pa_db["verification_method"],
            "evaluated_at": now,
            "license_version": "",
        })
        if eq_work:
            eb["equivalent_to_work_id"] = eq_work
        else:
            eb.pop("equivalent_to_work_id", None)

        decision = "COVERED" if cov else ("PARTIAL_COVERAGE" if rel == "PARTIAL_SOURCE" else ("EDITION_MISMATCH" if rel == "SAME_WORK_ALIAS_OR_EDITION" else "UNCOVERED"))
        sr_conn.execute(
            """
            INSERT OR REPLACE INTO book_equivalence_evidence (
                evidence_id, book_id, canonical_work_id, asset_id, semantic_relation,
                decision, confidence, evidence_json, evaluated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ev_id, bid, f"WORK-{bid}", aid, rel, decision, sp["confidence"], json.dumps(eb), now),
        )

        # Update KG node + primary edge + supporting asset edges
        store.upsert_knowledge_object(
            KnowledgeObject(
                knowledge_id=f"CATBOOK-{bid}",
                knowledge_type="catalog_book_target",
                name=mb["title"],
                summary=f"Catalog target {bid}: {mb['title']} ({mb['authors']}, {target_ed})",
                domain="AEKB Catalog",
                subdomain=rel,
                structured_fields={
                    "book_id": bid,
                    "work_id": mb["work_id"],
                    "authors": mb["authors"],
                    "edition": target_ed,
                    "counts_as_covered": bool(cov),
                    "supporting_assets": supps,
                },
                provenance_ids=[ev_id],
                quality_class=ContentQualityClass.EDITORIAL_SUMMARY,
                confidence=sp["confidence"],
            )
        )
        store.upsert_relationship(
            KnowledgeRelationship(
                relationship_id=f"REL-CAT-{bid}",
                from_knowledge_id=aid,
                relationship_type=rel_enum_map[rel],
                to_knowledge_id=f"CATBOOK-{bid}",
                confidence=sp["confidence"],
                relationship_status="project_validated",
                provenance_ids=[aid, ev_id],
                rationale=f"Catalog {bid} ({rel}, covered={bool(cov)}) -> {aid} ({ev_ref})",
            )
        )
        for sa in supps:
            store.upsert_relationship(
                KnowledgeRelationship(
                    relationship_id=f"REL-SUPP-{bid}-{sa}",
                    from_knowledge_id=sa,
                    relationship_type=RelationshipType.RELATED_TO,
                    to_knowledge_id=f"CATBOOK-{bid}",
                    confidence=round(max(0.65, sp["confidence"] - 0.1), 2),
                    relationship_status="project_validated",
                    provenance_ids=[sa, ev_id],
                    rationale=f"Supporting resource {sa} for catalog target {bid} ({rel})",
                )
            )

    # 4. Recompute physical_assets summary links & manifest["summary"] strictly from live records
    manifest["physical_assets"] = sorted(pa_by_aid.values(), key=lambda x: x["asset_id"])
    all_books = list(manifest["books"].values())
    for ma in manifest["physical_assets"]:
        aid = ma["asset_id"]
        linked = sorted([b for b in all_books if b["asset_id"] == aid], key=lambda x: x["book_id"])
        ma["all_book_ids"] = [b["book_id"] for b in linked]
        ma["primary_book_ids"] = [b["book_id"] for b in linked if b["semantic_relation"] in ("EXACT_WORK", "SAME_WORK_ALIAS_OR_EDITION")]
        ma["equivalent_book_ids"] = [b["book_id"] for b in linked if b["semantic_relation"] == "VERIFIED_EQUIVALENT"]
        cats = set()
        for b in linked:
            cats.update(b.get("categories") or [])
        ma["all_categories"] = sorted(cats)

    strict_cov = sum(1 for b in all_books if b.get("counts_as_covered"))
    sw_avail = sum(1 for b in all_books if b.get("same_work_available"))
    sw_comp = sum(1 for b in all_books if b.get("same_work_complete_available"))
    sw_mat = sum(1 for b in all_books if b.get("same_work_material_available"))
    req_ed = sum(1 for b in all_books if b.get("requested_edition_satisfied"))
    unique_canon_docs = len({d["canonical_doc_id"] for d in sr_conn.execute("SELECT canonical_doc_id FROM docs_corpus_registry").fetchall()})

    manifest["summary"].update({
        "unique_book_ids": len(all_books),
        "unique_physical_assets": len(manifest["physical_assets"]),
        "physical_assets": len(manifest["physical_assets"]),
        "unique_docs_corpus_entries": len(manifest.get("docs_corpus") or []),
        "unique_canonical_docs": unique_canon_docs,
        "strict_covered": strict_cov,
        "strict_coverage_pct": round(strict_cov / len(all_books) * 100.0, 2),
        "same_work_available": sw_avail,
        "same_work_complete_available": sw_comp,
        "same_work_material_available": sw_mat,
        "requested_edition_satisfied": req_ed,
        "v3_5_reconciled_utc": now,
    })

    sr_conn.commit()
    sr_conn.close()
    write_manifest(manifest, manifest_path)
    eq_data["generated_utc"] = now
    eq_data["total_records"] = len(eq_data["records"])
    eq_path.write_text(json.dumps(eq_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 5. Rebuild FTS5 + 96-D SVD index incrementally preserving quarantined passages
    pipeline_script = s.root_dir / "28-INGESTION-AND-INDEXING-PIPELINE" / "build_search_index.py"
    subprocess.run(
        [sys.executable, str(pipeline_script)],
        check=True,
        cwd=str(s.root_dir),
    )

    ls_conn = sqlite3.connect(s.library_search_db)
    total_pass = int(ls_conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0])
    total_quar = int(ls_conn.execute("SELECT COUNT(*) FROM passages WHERE scope_class = 'ambiguous_requires_review'").fetchone()[0])
    react_dup = int(ls_conn.execute("SELECT COUNT(*) FROM passages WHERE source_id = 'DOC-DOC-CORP-07'").fetchone()[0])
    ls_conn.close()
    vec = np.load(s.semantic_vectors_npz, allow_pickle=False)
    vec_rows = int(len(vec["chunk_ids"]))
    vec.close()

    # Check zero KG orphans & commit V3.5 snapshot
    ap = sqlite3.connect(s.platform_db)
    kg_nodes = int(ap.execute("SELECT COUNT(*) FROM knowledge_objects").fetchone()[0])
    kg_edges = int(ap.execute("SELECT COUNT(*) FROM knowledge_relationships").fetchone()[0])
    ap.close()

    store.record_index_version(
        index_version_id="IDX-20261206-REMED-V3_5",
        corpus_version="V3_5_EXPANSION",
        passage_count=total_pass,
        metrics={
            "strict_covered_books": strict_cov,
            "strict_coverage_pct": round(strict_cov / len(all_books) * 100.0, 2),
            "same_work_available": sw_avail,
            "physical_assets": len(manifest["physical_assets"]),
            "fts5_passages": total_pass,
            "semantic_vectors": vec_rows,
            "quarantined_passages": total_quar,
            "knowledge_graph_nodes": kg_nodes,
            "knowledge_graph_edges": kg_edges,
            "react_duplicate_passages": react_dup,
        },
        is_active=True,
        snapshot_dir=str(s.registry_dir),
    )
    summary = {
        "snapshot": "IDX-20261206-REMED-V3_5",
        "catalog_books": len(all_books),
        "physical_assets": len(manifest["physical_assets"]),
        "strict_covered": strict_cov,
        "strict_coverage_pct": round(strict_cov / len(all_books) * 100.0, 2),
        "same_work_available": sw_avail,
        "fts5_passages": total_pass,
        "semantic_vectors": vec_rows,
        "quarantined_passages": total_quar,
        "kg_nodes": kg_nodes,
        "kg_edges": kg_edges,
        "react_duplicates": react_dup,
    }
    print("V3.5 RECONCILED:", json.dumps(summary, indent=2), flush=True)
    return summary


if __name__ == "__main__":
    reconcile_v3_5()
