"""Cross-platform AEKB environment and runtime doctor."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from aekb.config import AEKBSettings
from aekb.retrieval.index_config import resolve_active_index_config


def main() -> int:
    settings = AEKBSettings()
    idx = resolve_active_index_config(settings)
    checks = {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "python_ok": sys.version_info >= (3, 11),
        "root_dir": str(settings.root_dir),
        "runtime_home": str(settings.runtime_home),
        "models_dir": str(settings.models_dir),
        "models_dir_exists": settings.models_dir.exists(),
        "active_index": idx.active_version,
        "index_dir": str(idx.index_dir),
        "search_db_exists": idx.search_db_path.exists(),
        "platform_db_exists": idx.knowledge_platform_db_path.exists(),
        "degraded": idx.degraded,
        "fallback_reasons": list(idx.fallback_reasons),
    }
    print(json.dumps(checks, indent=2))
    return 0 if checks["python_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
