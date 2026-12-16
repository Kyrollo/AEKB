"""Quickstart example: seed synthetic demo data and run a representative AEKB evidence query."""

from __future__ import annotations

import gc
import json
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT / "src"), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from aekb.config import AEKBSettings
from aekb.services.platform import AEKBPlatformService
from examples.seed_demo import seed_demo_workspace


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="aekb_demo_", ignore_cleanup_errors=True) as tmp:
        demo_root = Path(tmp)
        seed_demo_workspace(demo_root)
        settings = AEKBSettings(
            root_dir=demo_root,
            runtime_home_override=demo_root / "home",
            runtime_db_override=demo_root / "data" / "runtime" / "aekb_runtime.db",
        )
        svc = AEKBPlatformService(settings)
        try:
            bundle = svc.aekb_search_evidence(
                query="Transactional Outbox idempotency",
                top_k=3,
                mode="bm25",
            )
            print(json.dumps({
                "query": bundle["query"]["raw_query"],
                "support_state": bundle["support_state"],
                "item_count": len(bundle["items"]),
                "top_title": bundle["items"][0]["provenance"]["title"] if bundle["items"] else None,
            }, indent=2))
        finally:
            for attr in ("store", "registry"):
                obj = getattr(svc, attr, None)
                close_fn = getattr(obj, "close", None)
                if callable(close_fn):
                    close_fn()
            del svc
            gc.collect()


if __name__ == "__main__":
    main()
