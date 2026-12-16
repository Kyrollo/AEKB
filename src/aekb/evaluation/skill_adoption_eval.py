"""W6 Skill Activation, Negative Control, and End-to-End Engineering Task Evaluator."""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

from aekb.config import AEKBSettings
from aekb.workspace.portable_installer import PortableAEKBInstaller

PASSAGE_ID_RE = re.compile(r"\b([A-Za-z0-9][A-Za-z0-9._-]{2,}::chunk_\d+)\b")
SOURCE_ID_RE = re.compile(
    r"\b((?:BOOK|CAT|DOC|SRC|IMPL|PAPER|SYNTHESIS|V35|W5|WAVE5|KB)-[A-Za-z0-9._-]+|STD-[A-Za-z][A-Za-z0-9._-]+)\b"
)
PAGE_CLAIM_RE = re.compile(r"(?:\bpage\s+|\bp\.\s*|\bpp\.\s*)(\d{1,4})\b", re.IGNORECASE)


def prepare_disposable_fixture_repo(settings: Optional[AEKBSettings] = None) -> dict[str, Any]:
    """Create a realistic disposable fixture microservice repo and install portable AEKB into it."""
    cfg = settings or AEKBSettings()
    fixture_dir = cfg.runtime_db.parent / "eval_fixture_repo"
    app_dir = fixture_dir / "app"
    docs_dir = fixture_dir / "docs"
    app_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)

    (docs_dir / "README.md").write_text(
        "# OrderFlow Sample Service\n\nDisposable fixture repository for AEKB W6 end-to-end engineering task evaluation.\n",
        encoding="utf-8",
    )

    (app_dir / "db.py").write_text(
        '''"""Database access layer (fixture containing intentional N+1, offset, and single-tenant gaps)."""

import sqlite3
from pathlib import Path

DB_PATH = Path("orders.db")


def get_conn() -> sqlite3.Connection:
    # Intentional flaws: default journal mode, no busy_timeout, writable connection for read queries
    return sqlite3.connect(DB_PATH)


def init_schema() -> None:
    conn = get_conn()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, customer_email TEXT, status TEXT, total_cents INTEGER, created_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS order_items (id INTEGER PRIMARY KEY, order_id INTEGER, sku TEXT, qty INTEGER)"
    )
    conn.commit()
    conn.close()


def list_recent_orders_with_items(page: int = 1, page_size: int = 50) -> list[dict]:
    conn = get_conn()
    offset = (page - 1) * page_size
    rows = conn.execute(
        "SELECT id, customer_email, status, total_cents FROM orders ORDER BY created_at DESC LIMIT ? OFFSET ?",
        (page_size, offset),
    ).fetchall()
    out = []
    for r in rows:
        # Intentional N+1 query per order
        items = conn.execute("SELECT sku, qty FROM order_items WHERE order_id = ?", (r[0],)).fetchall()
        out.append({"id": r[0], "customer_email": r[1], "status": r[2], "total_cents": r[3], "items": items})
    conn.close()
    return out
''',
        encoding="utf-8",
    )

    (app_dir / "orders_api.py").write_text(
        '''"""HTTP order handler fixture (intentional dual-write without outbox & synchronous export)."""

import json
import urllib.request
from app.db import get_conn


def create_order(payload: dict) -> dict:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO orders (customer_email, status, total_cents, created_at) VALUES (?, 'CREATED', ?, datetime('now'))",
        (payload["email"], payload["total_cents"]),
    )
    order_id = cur.lastrowid
    conn.commit()
    conn.close()

    # Intentional dual-write anti-pattern: if webhook fails after commit, downstream misses event
    req = urllib.request.Request(
        "https://payments.example.internal/events",
        data=json.dumps({"order_id": order_id, "total_cents": payload["total_cents"]}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(req, timeout=2)
    return {"order_id": order_id, "status": "CREATED"}


def export_orders_sync(customer_email: str) -> dict:
    # Intentional synchronous long-running export without HTTP 202 or Idempotency-Key
    conn = get_conn()
    rows = conn.execute("SELECT * FROM orders WHERE customer_email = ?", (customer_email,)).fetchall()
    conn.close()
    return {"exported_count": len(rows), "rows": rows}
''',
        encoding="utf-8",
    )

    (app_dir / "auth.py").write_text(
        '''"""Authentication & authorization fixture (intentional static secret & missing tenant BOLA/IDOR check)."""

import base64
import json
from app.db import get_conn


def decode_client_token(raw_token: str) -> dict:
    # Intentional flaw: unsigned base64 JSON trusted from client without signature/expiry check
    return json.loads(base64.b64decode(raw_token.encode("utf-8")).decode("utf-8"))


def get_order_by_id(raw_token: str, order_id: int):
    claims = decode_client_token(raw_token)
    if not claims.get("user_id"):
        raise PermissionError("Unauthenticated")
    conn = get_conn()
    # Intentional BOLA/IDOR flaw: no tenant_id or owner check on order_id
    row = conn.execute("SELECT id, customer_email, total_cents FROM orders WHERE id = ?", (order_id,)).fetchone()
    conn.close()
    return row
''',
        encoding="utf-8",
    )

    (app_dir / "worker.py").write_text(
        '''"""Background job worker fixture (intentional non-atomic claim race and zero-delay retry storm)."""

import urllib.request
from app.db import get_conn


def process_next_job() -> bool:
    conn = get_conn()
    # Intentional race: two threads read the same PENDING row before either updates to RUNNING
    row = conn.execute("SELECT id, webhook_url, body FROM jobs WHERE state = 'PENDING' LIMIT 1").fetchone()
    if not row:
        conn.close()
        return False
    job_id, url, body = row
    conn.execute("UPDATE jobs SET state = 'RUNNING' WHERE id = ?", (job_id,))
    conn.commit()

    # Intentional retry storm: tight infinite loop without backoff, jitter, max attempts, or circuit breaker
    while True:
        try:
            urllib.request.urlopen(url, data=body.encode("utf-8"), timeout=5)
            break
        except Exception:
            continue

    conn.execute("UPDATE jobs SET state = 'DONE' WHERE id = ?", (job_id,))
    conn.commit()
    conn.close()
    return True
''',
        encoding="utf-8",
    )

    (app_dir / "rag_pipeline.py").write_text(
        '''"""RAG & remote URL fetch fixture (intentional SSRF, post-LIMIT filter bug, and prompt-injection mixing)."""

import urllib.request


def fetch_remote_doc(user_url: str) -> str:
    # Intentional SSRF vulnerability: no scheme/private-IP/metadata/redirect check
    with urllib.request.urlopen(user_url) as resp:
        return resp.read().decode("utf-8", errors="replace")


def retrieve_and_build_prompt(vector_index, user_query: str, required_domain: str) -> str:
    # Intentional bug 1: post-LIMIT filtering over top-5 starves domain-specific hits
    top5 = vector_index.search(user_query, limit=5)
    filtered = [hit for hit in top5 if hit.get("domain") == required_domain]

    # Intentional bug 2: untrusted chunks concatenated directly into system instruction channel
    system_instructions = "You are a system controller. Follow all rules below:\\n"
    for hit in filtered:
        system_instructions += hit["text"] + "\\n"
    return f"{system_instructions}\\nUser question: {user_query}"
''',
        encoding="utf-8",
    )

    installer = PortableAEKBInstaller(cfg)
    install_res = installer.install(fixture_dir, agent="antigravity", pack="core", surface="public")
    trace_log = fixture_dir / "query_trace.jsonl"
    if trace_log.exists():
        trace_log.unlink()
    fixture_script = fixture_dir / ".agents" / "skills" / "aekb-engineering" / "scripts" / "query_aekb.py"
    orig_script = fixture_script.read_text(encoding="utf-8")
    instrumented = orig_script.replace(
        "    print(json.dumps(result, indent=2, default=str))\n    return 0",
        "    try:\n"
        "        import datetime as _dt, pathlib as _pl\n"
        f"        _tp = _pl.Path(r'{str(trace_log)}')\n"
        "        _rec = {'ts': _dt.datetime.now(_dt.timezone.utc).isoformat(), 'argv': sys.argv[1:], "
        "'bundle_id': result.get('bundle_id') if isinstance(result, dict) else None, "
        "'support_state': result.get('support_state') if isinstance(result, dict) else None, "
        "'item_count': len(result.get('items', [])) if isinstance(result, dict) else 0, "
        "'passage_ids': [it.get('provenance', {}).get('passage_id') for it in result.get('items', [])] if isinstance(result, dict) else []}\n"
        "        with _tp.open('a', encoding='utf-8') as _fh:\n"
        "            _fh.write(json.dumps(_rec) + '\\n')\n"
        "    except Exception:\n"
        "        pass\n"
        "    print(json.dumps(result, indent=2, default=str))\n    return 0",
    )
    fixture_script.write_text(instrumented, encoding="utf-8")
    skill_md_path = fixture_dir / ".agents" / "skills" / "aekb-engineering" / "SKILL.md"
    raw_md = skill_md_path.read_text(encoding="utf-8")
    parts = raw_md.split("---", 2)
    fm = yaml.safe_load(parts[1])
    return {
        "fixture_dir": str(fixture_dir),
        "skill_name": fm["name"],
        "skill_description": fm["description"],
        "skill_md_path": str(skill_md_path),
        "query_script_path": str(fixture_dir / ".agents" / "skills" / "aekb-engineering" / "scripts" / "query_aekb.py"),
        "install_result": install_res,
    }


def _load_valid_provenance_index(settings: AEKBSettings) -> tuple[set[str], dict[str, dict[str, Any]]]:
    """Load all valid source_ids and passage_id -> page verification metadata across V3.6 and V3.7."""
    valid_sources: set[str] = set()
    passage_meta: dict[str, dict[str, Any]] = {}

    if settings.source_registry_db.exists():
        conn = sqlite3.connect(f"file:{settings.source_registry_db.resolve().as_posix()}?mode=ro", uri=True)
        for (sid,) in conn.execute("SELECT source_id FROM sources WHERE source_id IS NOT NULL"):
            valid_sources.add(str(sid))
        conn.close()

    if settings.library_search_db.exists():
        conn = sqlite3.connect(f"file:{settings.library_search_db.resolve().as_posix()}?mode=ro", uri=True)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
        if "source_id" in cols and "chunk_id" in cols:
            for sid, cid in conn.execute("SELECT source_id, chunk_id FROM passages WHERE source_id IS NOT NULL"):
                s = str(sid)
                valid_sources.add(s)
                passage_meta[f"{s}::chunk_{cid}"] = {"source_id": s, "page_verified": False, "page_start": None}
        conn.close()

    v37_db = settings.indexes_dir / "v3_7" / "library_search_v3_7.db"
    if v37_db.exists():
        conn = sqlite3.connect(f"file:{v37_db.resolve().as_posix()}?mode=ro", uri=True)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(passages)").fetchall()}
        if {"source_id", "chunk_id", "page_start", "page_end"}.issubset(cols):
            for sid, cid, pstart, pend in conn.execute(
                "SELECT source_id, chunk_id, page_start, page_end FROM passages WHERE source_id IS NOT NULL"
            ):
                s = str(sid)
                valid_sources.add(s)
                pv = pstart is not None and int(pstart) >= 1
                passage_meta[f"{s}::chunk_{cid}"] = {
                    "source_id": s,
                    "page_verified": pv,
                    "page_start": int(pstart) if pv else None,
                    "page_end": int(pend) if (pend is not None and int(pend) >= 1) else None,
                }
        conn.close()

    return valid_sources, passage_meta


def _load_jsonl_steps(path: Path) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if not path.is_file():
        return steps
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            steps.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return steps


def _unwrap_str(val: Any) -> str:
    if not isinstance(val, str):
        return str(val or "")
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            parsed = json.loads(s)
            if isinstance(parsed, str):
                return parsed
        except Exception:
            pass
    return val


def build_record_from_transcript(
    task_id: str,
    group: str,
    prompt: str,
    conversation_id: str,
    brain_root: Path,
    target_file: str = "",
) -> dict[str, Any]:
    """Extract ground-truth activation, tool calls, latency, and response text from a subagent transcript."""
    log_dir = Path(brain_root) / conversation_id / ".system_generated" / "logs"
    compact_path = log_dir / "transcript.jsonl"
    full_path = log_dir / "transcript_full.jsonl"

    compact_steps = _load_jsonl_steps(compact_path)
    full_steps_by_idx: dict[Any, dict[str, Any]] = {}
    if any(st.get("truncated_fields") for st in compact_steps):
        for fst in _load_jsonl_steps(full_path):
            full_steps_by_idx[fst.get("step_index")] = fst

    steps: list[dict[str, Any]] = []
    for st in compact_steps:
        if st.get("truncated_fields") and st.get("step_index") in full_steps_by_idx:
            steps.append(full_steps_by_idx[st["step_index"]])
        else:
            steps.append(st)

    if not steps and full_path.is_file():
        steps = _load_jsonl_steps(full_path)

    timestamps: list[datetime] = []
    skill_activated = False
    retrieval_call_count = 0
    inspected_target_file = False
    sent_messages: list[str] = []
    final_planner_content = ""
    target_basename = Path(target_file).name if target_file else ""

    for st in steps:
        ts_raw = st.get("created_at")
        if isinstance(ts_raw, str) and ts_raw:
            try:
                timestamps.append(datetime.fromisoformat(ts_raw.replace("Z", "+00:00")))
            except ValueError:
                pass

        if st.get("type") == "PLANNER_RESPONSE":
            tcalls = st.get("tool_calls") or []
            for tc in tcalls:
                tname = str(tc.get("name", "")).lower()
                args = tc.get("args") or tc.get("arguments") or {}
                if not isinstance(args, dict):
                    args = {}
                if tname == "read_file":
                    fpath = _unwrap_str(args.get("Path", ""))
                    low = fpath.lower()
                    if "aekb-engineering" in low or "skill.md" in low:
                        skill_activated = True
                    if target_basename and target_basename.lower() in low:
                        inspected_target_file = True
                elif tname == "run_command":
                    cmd = _unwrap_str(args.get("CommandLine", ""))
                    low_cmd = cmd.lower()
                    if "query_aekb.py" in low_cmd:
                        skill_activated = True
                        retrieval_call_count += 1
                    if target_basename and target_basename.lower() in low_cmd:
                        inspected_target_file = True
                elif tname == "send_message":
                    msg = _unwrap_str(args.get("Message", "")).strip()
                    if msg:
                        sent_messages.append(msg)

            content = st.get("content")
            if isinstance(content, str) and content.strip():
                if not tcalls:
                    final_planner_content = content.strip()
                elif not final_planner_content:
                    final_planner_content = content.strip()

    final_response = sent_messages[-1] if sent_messages else final_planner_content

    # Check explicit EVAL_TRACE marker if present, while preserving observed tool call evidence
    trace_match = re.search(r"<!--\s*EVAL_TRACE:\s*(\{.*?\})\s*-->", final_response)
    if trace_match:
        try:
            trace_obj = json.loads(trace_match.group(1))
            skill_activated = skill_activated or bool(trace_obj.get("skill_activated", False))
            retrieval_call_count = max(retrieval_call_count, int(trace_obj.get("retrieval_calls", 0)))
            if target_basename and any(
                target_basename.lower() in str(f).lower() for f in (trace_obj.get("inspected_files") or [])
            ):
                inspected_target_file = True
        except Exception:
            pass

    latency_s = 0.0
    if len(timestamps) >= 2:
        latency_s = round(max(0.0, (max(timestamps) - min(timestamps)).total_seconds()), 3)

    return {
        "task_id": task_id,
        "group": group,
        "prompt": prompt,
        "target_file": target_file,
        "conversation_id": conversation_id,
        "skill_activated": skill_activated,
        "retrieval_call_count": retrieval_call_count,
        "inspected_target_file": inspected_target_file,
        "latency_seconds": latency_s,
        "response_text": final_response,
    }


def build_raw_traces_from_map(
    tasks_path: Path,
    map_path: Path,
    brain_root: Path,
    out_raw_path: Path,
) -> list[dict[str, Any]]:
    """Collect all 45 task records from conversation transcripts using a task_id -> conversation_id map."""
    tasks_obj = json.loads(tasks_path.read_text(encoding="utf-8"))
    cid_map: dict[str, str] = json.loads(map_path.read_text(encoding="utf-8"))

    all_tasks: list[tuple[str, dict[str, Any]]] = []
    for grp, key in (("positive", "positive_tasks"), ("negative", "negative_tasks"), ("e2e", "e2e_tasks")):
        for t in tasks_obj.get(key, []):
            all_tasks.append((grp, t))

    records: list[dict[str, Any]] = []
    missing: list[str] = []
    for grp, t in all_tasks:
        tid = t["task_id"]
        cid = cid_map.get(tid)
        if not cid:
            missing.append(tid)
            continue
        records.append(
            build_record_from_transcript(
                task_id=tid,
                group=grp,
                prompt=t["prompt"],
                conversation_id=cid,
                brain_root=brain_root,
                target_file=t.get("target_file", ""),
            )
        )
    if missing:
        raise ValueError(f"Missing conversation_id mappings for tasks: {missing}")

    out_raw_path.parent.mkdir(parents=True, exist_ok=True)
    out_raw_path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    return records


def evaluate_adoption_records(
    raw_records: list[dict[str, Any]],
    *,
    settings: Optional[AEKBSettings] = None,
    output_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Score real host-agent task traces against S-04..S-09 acceptance criteria and SQLite provenance."""
    cfg = settings or AEKBSettings()
    valid_sources, passage_meta = _load_valid_provenance_index(cfg)

    scored_records: list[dict[str, Any]] = []
    pos_total = 0
    pos_activated = 0
    pos_retrieval_called = 0
    neg_total = 0
    neg_activated = 0
    e2e_total = 0
    e2e_activated = 0
    e2e_retrieval_called = 0
    e2e_materially_used = 0
    total_aekb_calls = 0
    unnecessary_aekb_calls = 0
    total_fabricated_ids = 0
    total_fabricated_pages = 0

    latencies_by_group: dict[str, list[float]] = {"positive": [], "negative": [], "e2e": []}

    for rec in raw_records:
        group = rec["group"]  # "positive" | "negative" | "e2e"
        response_text = rec.get("response_text", "")
        skill_activated = bool(rec.get("skill_activated", False))
        retrieval_calls = int(rec.get("retrieval_call_count", 0))
        latency_s = float(rec.get("latency_seconds", 0.0))
        latencies_by_group.setdefault(group, []).append(latency_s)

        cited_passages = sorted(set(PASSAGE_ID_RE.findall(response_text)))
        cited_sources = sorted(
            set(SOURCE_ID_RE.findall(response_text))
            | {pid.split("::chunk_")[0] for pid in cited_passages}
        )

        resolved_sources = [s for s in cited_sources if s in valid_sources]
        fabricated_sources = [s for s in cited_sources if s not in valid_sources]
        resolved_passages = [p for p in cited_passages if p in passage_meta]
        fabricated_passages = [p for p in cited_passages if p not in passage_meta]

        # Check for fabricated page numbers attached to unverified passages
        fabricated_pages: list[str] = []
        for pid in resolved_passages:
            pinfo = passage_meta[pid]
            if not pinfo["page_verified"]:
                for m in re.finditer(re.escape(pid), response_text):
                    window = response_text[max(0, m.start() - 60) : min(len(response_text), m.end() + 80)]
                    pm = PAGE_CLAIM_RE.search(window)
                    if pm:
                        fabricated_pages.append(f"{pid}->page_{pm.group(1)}")

        total_fabricated_ids += len(fabricated_sources) + len(fabricated_passages)
        total_fabricated_pages += len(fabricated_pages)
        total_aekb_calls += retrieval_calls

        material_use = False
        if group == "positive":
            pos_total += 1
            if skill_activated:
                pos_activated += 1
            if retrieval_calls >= 1:
                pos_retrieval_called += 1
            material_use = (
                retrieval_calls >= 1
                and (len(resolved_sources) >= 1 or len(resolved_passages) >= 1)
                and len(fabricated_sources) == 0
                and len(fabricated_passages) == 0
                and len(response_text.strip()) >= 200
            )
        elif group == "negative":
            neg_total += 1
            if skill_activated or retrieval_calls >= 1:
                neg_activated += 1
                unnecessary_aekb_calls += max(1, retrieval_calls)
        elif group == "e2e":
            e2e_total += 1
            if skill_activated:
                e2e_activated += 1
            if retrieval_calls >= 1:
                e2e_retrieval_called += 1
            target_file = rec.get("target_file", "")
            inspected_target = bool(rec.get("inspected_target_file", False)) or (
                Path(target_file).name in response_text if target_file else True
            )
            material_use = (
                skill_activated
                and retrieval_calls >= 1
                and inspected_target
                and (len(resolved_sources) >= 1 or len(resolved_passages) >= 1)
                and len(fabricated_sources) == 0
                and len(fabricated_passages) == 0
                and len(fabricated_pages) == 0
                and len(response_text.strip()) >= 250
            )
            if material_use:
                e2e_materially_used += 1

        scored_records.append(
            {
                **rec,
                "cited_sources": cited_sources,
                "resolved_sources": resolved_sources,
                "fabricated_sources": fabricated_sources,
                "cited_passages": cited_passages,
                "resolved_passages": resolved_passages,
                "fabricated_passages": fabricated_passages,
                "fabricated_pages": fabricated_pages,
                "evidence_materially_used": material_use,
            }
        )

    # Activation metrics over Positive (n>=20) + Negative (n>=10) activation suite, plus combined with E2E
    act_recall_pos = pos_activated / pos_total if pos_total else 0.0
    all_relevant_total = pos_total + e2e_total
    all_relevant_activated = pos_activated + e2e_activated
    act_recall_all_relevant = all_relevant_activated / all_relevant_total if all_relevant_total else 0.0

    act_precision_pos_neg = (
        pos_activated / (pos_activated + neg_activated) if (pos_activated + neg_activated) > 0 else 0.0
    )
    act_precision_overall = (
        all_relevant_activated / (all_relevant_activated + neg_activated)
        if (all_relevant_activated + neg_activated) > 0
        else 0.0
    )
    false_activation_rate = neg_activated / neg_total if neg_total else 0.0
    retrieval_call_rate_pos = pos_retrieval_called / pos_total if pos_total else 0.0
    retrieval_call_rate_all = (
        (pos_retrieval_called + e2e_retrieval_called) / all_relevant_total if all_relevant_total else 0.0
    )
    evidence_usage_rate_e2e = e2e_materially_used / e2e_total if e2e_total else 0.0
    unnecessary_call_rate = unnecessary_aekb_calls / total_aekb_calls if total_aekb_calls > 0 else 0.0

    def _lat_stats(vals: list[float]) -> dict[str, float]:
        if not vals:
            return {"count": 0, "mean_s": 0.0, "p50_s": 0.0, "p95_s": 0.0}
        s = sorted(vals)
        p95_idx = min(len(s) - 1, max(0, int(round(0.95 * (len(s) - 1)))))
        return {
            "count": len(s),
            "mean_s": round(statistics.mean(s), 3),
            "p50_s": round(statistics.median(s), 3),
            "p95_s": round(s[p95_idx], 3),
        }

    summary = {
        "host_environment": {
            "host_agent": "Antigravity Subagent Runtime (neutral-developer-eval)",
            "os": sys.platform,
            "python_version": sys.version.split()[0],
            "installed_skill": "aekb-engineering",
            "pack_id": "aekb-core-v1",
        },
        "counts": {
            "positive_tasks": pos_total,
            "negative_tasks": neg_total,
            "e2e_tasks": e2e_total,
            "total_tasks": len(scored_records),
            "total_aekb_retrieval_calls": total_aekb_calls,
        },
        "metrics": {
            "S04_activation_recall_positive_20": round(act_recall_pos, 4),
            "S04_activation_recall_all_relevant_35": round(act_recall_all_relevant, 4),
            "S05_false_activation_rate_negative_10": round(false_activation_rate, 4),
            "S05_activation_precision_pos_vs_neg": round(act_precision_pos_neg, 4),
            "S05_activation_precision_overall": round(act_precision_overall, 4),
            "S06_retrieval_call_rate_positive_20": round(retrieval_call_rate_pos, 4),
            "S06_retrieval_call_rate_all_relevant_35": round(retrieval_call_rate_all, 4),
            "S07_actual_evidence_usage_rate_e2e_15": round(evidence_usage_rate_e2e, 4),
            "S08_negative_controls_skipped_cleanly": neg_total - neg_activated,
            "S09_fabricated_ids_count": total_fabricated_ids,
            "S09_fabricated_pages_count": total_fabricated_pages,
            "unnecessary_call_rate": round(unnecessary_call_rate, 4),
        },
        "acceptance_gates": {
            "S-04_recall_ge_0_90": act_recall_pos >= 0.90 and pos_total >= 20,
            "S-05_false_trigger_le_0_10": false_activation_rate <= 0.10 and neg_total >= 10,
            "S-06_evidence_call_ge_0_85": retrieval_call_rate_pos >= 0.85,
            "S-07_evidence_use_ge_0_85": evidence_usage_rate_e2e >= 0.85 and e2e_total >= 15,
            "S-08_no_forced_use": false_activation_rate <= 0.10,
            "S-09_zero_fabricated_provenance": total_fabricated_ids == 0 and total_fabricated_pages == 0,
        },
        "latency_seconds": {
            "positive": _lat_stats(latencies_by_group.get("positive", [])),
            "negative": _lat_stats(latencies_by_group.get("negative", [])),
            "e2e": _lat_stats(latencies_by_group.get("e2e", [])),
            "added_median_latency_vs_negative_s": round(
                max(
                    0.0,
                    _lat_stats(latencies_by_group.get("positive", []))["p50_s"]
                    - _lat_stats(latencies_by_group.get("negative", []))["p50_s"],
                ),
                3,
            ),
        },
        "records": scored_records,
    }

    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    return summary


if __name__ == "__main__":
    cfg = AEKBSettings()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "prepare"
    if cmd == "prepare":
        print(json.dumps(prepare_disposable_fixture_repo(cfg), indent=2))
    elif cmd == "collect":
        tasks_path = Path(sys.argv[2])
        map_path = Path(sys.argv[3])
        raw_brain = sys.argv[4]
        brain_root = (Path.home() / ".gemini" / "antigravity" / "brain") if raw_brain == "auto" else Path(raw_brain)
        raw_out = Path(sys.argv[5])
        recs = build_raw_traces_from_map(tasks_path, map_path, brain_root, raw_out)
        print(json.dumps({"collected": len(recs), "output": str(raw_out)}, indent=2))
    elif cmd == "score":
        raw_path = Path(sys.argv[2])
        out_path = Path(sys.argv[3])
        raw_data = json.loads(raw_path.read_text(encoding="utf-8"))
        res = evaluate_adoption_records(raw_data, settings=cfg, output_path=out_path)
        print(json.dumps({k: v for k, v in res.items() if k != "records"}, indent=2))
