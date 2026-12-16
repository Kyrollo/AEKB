#!/usr/bin/env python3
"""Portable AEKB evidence CLI bridge for agent runtimes without direct MCP tool support."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional


def _http_json(base_url: str, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    token = os.environ.get("AEKB_API_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _discover_runtime_root() -> Optional[str]:
    env_root = os.environ.get("AEKB_ROOT", "").strip()
    if env_root and os.path.isdir(env_root):
        return env_root
    from pathlib import Path

    script_path = Path(__file__).resolve()
    search_starts = [script_path.parent, Path.cwd().resolve()]
    for start in search_starts:
        for candidate in (start, *start.parents):
            manifest = candidate / ".aekb-install.json"
            if manifest.is_file():
                try:
                    data = json.loads(manifest.read_text(encoding="utf-8"))
                    rt_home = data.get("aekb_runtime_home")
                    if rt_home and os.path.isdir(rt_home):
                        os.environ.setdefault("AEKB_HOME", str(rt_home))
                    idx_override = str(data.get("aekb_index_version_override") or "").strip().upper()
                    if idx_override in {"V3_6", "V3_7"}:
                        os.environ.setdefault("AEKB_INDEX_VERSION", idx_override)
                    rt = data.get("aekb_runtime_root")
                    if rt and os.path.isdir(rt):
                        return str(rt)
                except Exception:
                    pass
            if (candidate / "src" / "aekb" / "__init__.py").is_file():
                return str(candidate)
    return None


def _get_local_service():
    from pathlib import Path
    import subprocess

    rt_root = _discover_runtime_root()
    if rt_root:
        os.environ.setdefault("AEKB_ROOT", rt_root)
        src_dir = str(Path(rt_root) / "src")
        if src_dir not in sys.path:
            sys.path.insert(0, src_dir)
    try:
        from aekb.services.platform import AEKBPlatformService

        return AEKBPlatformService()
    except ImportError:
        if rt_root and os.environ.get("_AEKB_REEXEC") != "1":
            venv_win = Path(rt_root) / ".venv" / "Scripts" / "python.exe"
            venv_unix = Path(rt_root) / ".venv" / "bin" / "python"
            py_bin = venv_win if venv_win.is_file() else (venv_unix if venv_unix.is_file() else None)
            if py_bin and Path(sys.executable).resolve() != py_bin.resolve():
                env = {**os.environ, "AEKB_ROOT": rt_root, "PYTHONPATH": str(Path(rt_root) / "src"), "_AEKB_REEXEC": "1"}
                proc = subprocess.run([str(py_bin), str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
                raise SystemExit(proc.returncode)
        raise


def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
    api_url = os.environ.get("AEKB_API_URL", "").strip()
    if api_url:
        if args.command == "search":
            return _http_json(
                api_url,
                "POST",
                "/v1/evidence/search",
                {
                    "query": args.query,
                    "top_k": args.top_k,
                    "mode": args.mode,
                    "domain": args.domain,
                },
            )
        if args.command == "examples":
            return _http_json(
                api_url,
                "POST",
                "/v1/evidence/examples",
                {"topic": args.topic, "language": args.language, "top_k": args.top_k},
            )
        if args.command == "passage":
            return _http_json(
                api_url,
                "GET",
                f"/v1/evidence/passages/{urllib.parse.quote(args.passage_id, safe='')}?context_window={args.context_window}",
            )
        if args.command == "source":
            return _http_json(
                api_url,
                "GET",
                f"/v1/evidence/sources/{urllib.parse.quote(args.source_id, safe='')}",
            )
        if args.command == "check":
            return _http_json(
                api_url,
                "POST",
                "/v1/evidence/check",
                {"claim": args.claim, "passage_ids": args.passage_id or None, "top_k": args.top_k},
            )
        if args.command == "health":
            return _http_json(api_url, "GET", "/v1/health/runtime")

    svc = _get_local_service()
    if args.command == "search":
        if hasattr(svc, "aekb_search_evidence"):
            return svc.aekb_search_evidence(
                query=args.query,
                top_k=args.top_k,
                mode=args.mode,
                domain=args.domain,
            )
        return svc.retrieval.search_evidence(
            query=args.query,
            top_k=args.top_k,
            mode=args.mode,
            domain=args.domain,
        ).model_dump()
    if args.command == "examples":
        if hasattr(svc, "aekb_find_examples"):
            return svc.aekb_find_examples(topic=args.topic, language=args.language, top_k=args.top_k)
        q = f"{args.topic} {args.language or ''} example pattern".strip()
        return svc.retrieval.search_evidence(query=q, top_k=args.top_k, mode="hybrid").model_dump()
    if args.command == "passage":
        if hasattr(svc, "aekb_get_passage"):
            return svc.aekb_get_passage(args.passage_id, context_window=args.context_window)
        return svc.retrieval.resolve_citations([args.passage_id])
    if args.command == "source":
        if hasattr(svc, "aekb_get_source"):
            return svc.aekb_get_source(args.source_id)
        return svc.get_source_details(args.source_id)
    if args.command == "check":
        if hasattr(svc, "aekb_check_evidence"):
            return svc.aekb_check_evidence(
                claim=args.claim,
                passage_ids=args.passage_id or None,
                top_k=args.top_k,
            )
        return svc.retrieval.search_evidence(query=args.claim, top_k=args.top_k, mode="hybrid").model_dump()
    if args.command == "health":
        return svc.get_runtime_health().model_dump()
    raise ValueError(f"Unsupported command: {args.command}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Portable AEKB evidence retrieval helper.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="Search AEKB engineering evidence.")
    p_search.add_argument("query", help="Engineering query text.")
    p_search.add_argument("--top-k", type=int, default=6)
    p_search.add_argument("--mode", default="hybrid", choices=["hybrid", "bm25", "semantic"])
    p_search.add_argument("--domain", default=None)

    p_ex = sub.add_parser("examples", help="Find code or architectural implementation examples.")
    p_ex.add_argument("topic", help="Pattern or implementation topic.")
    p_ex.add_argument("--language", default=None)
    p_ex.add_argument("--top-k", type=int, default=5)

    p_pas = sub.add_parser("passage", help="Inspect a passage by passage_id.")
    p_pas.add_argument("passage_id")
    p_pas.add_argument("--context-window", type=int, default=1)

    p_src = sub.add_parser("source", help="Inspect canonical SourceRef metadata.")
    p_src.add_argument("source_id")

    p_chk = sub.add_parser("check", help="Check evidence support for a claim.")
    p_chk.add_argument("claim")
    p_chk.add_argument("--passage-id", action="append", default=[])
    p_chk.add_argument("--top-k", type=int, default=5)

    sub.add_parser("health", help="Inspect AEKB runtime health.")

    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
        return 1
    diag = result.get("diagnostics") if isinstance(result, dict) else None
    is_degraded = bool((diag or {}).get("degraded")) or bool(isinstance(result, dict) and result.get("degraded"))
    if is_degraded:
        fb_reason = (diag or {}).get("fallback_reason") or (
            "; ".join(result.get("fallback_reasons") or []) if isinstance(result, dict) else ""
        )
        print(f"[AEKB DEGRADED] fallback_reason={fb_reason or 'degraded_runtime'}", file=sys.stderr)
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
