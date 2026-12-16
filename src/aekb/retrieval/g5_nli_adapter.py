"""Experimental local NLI adapter for G5 claim verification (WP-0.5R Phase 4).

Strictly local-only and lazy-loading:
- Zero model imports or weight loads on module import or `__init__()`.
- `local_files_only=True` by default; never triggers network weight downloads.
- Hosted inference APIs are strictly forbidden.
- Degrades safely with `ABSTAINED_DEGRADED` / `UNCERTAIN` when weights, runtime
  dependencies, device availability, timeout budgets, or confidence margins fail.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence, runtime_checkable

DEFAULT_NLI_MODEL_ID = "cross-encoder/nli-deberta-v3-small"
DEFAULT_ID2LABEL: dict[int, str] = {
    0: "contradiction",
    1: "entailment",
    2: "neutral",
}
_CANONICAL_LABELS: tuple[str, ...] = ("contradiction", "entailment", "neutral")
_REMOTE_URL_RE = re.compile(r"^\s*(?:https?|ftp|s3|gs)://", re.IGNORECASE)
_HOSTED_HOST_RE = re.compile(r"api-inference\.huggingface\.co|router\.huggingface\.co|openai\.com|anthropic\.com", re.IGNORECASE)


@dataclass(frozen=True)
class NLIConfig:
    """Configuration for bounded, local-only NLI inference."""

    model_id: str = DEFAULT_NLI_MODEL_ID
    local_model_dir: Optional[str] = None
    local_files_only: bool = True
    allow_hosted_api: bool = False
    batch_size: int = 8
    max_batch_size: int = 32
    max_length: int = 512
    device: str = "auto"
    timeout_seconds: float = 10.0
    min_entailment_prob: float = 0.55
    min_contradiction_prob: float = 0.55
    min_margin: float = 0.15
    max_pairs_per_call: int = 128

    def __post_init__(self) -> None:
        if self.allow_hosted_api:
            raise ValueError("Hosted NLI inference APIs are strictly forbidden in AEKB G5.")
        mid = (self.model_id or "").strip()
        if not mid:
            raise ValueError("model_id must be non-empty.")
        if _REMOTE_URL_RE.match(mid) or _HOSTED_HOST_RE.search(mid):
            raise ValueError(f"Remote or hosted NLI endpoints are forbidden: {mid}")
        if self.local_model_dir is not None:
            lmd = self.local_model_dir.strip()
            if _REMOTE_URL_RE.match(lmd) or _HOSTED_HOST_RE.search(lmd):
                raise ValueError(f"Remote or hosted local_model_dir is forbidden: {lmd}")
        if self.device not in {"cpu", "cuda", "auto"}:
            raise ValueError(f"Unsupported NLI device {self.device!r}; expected 'cpu', 'cuda', or 'auto'.")
        if self.max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        if self.batch_size < 1:
            raise ValueError("batch_size must be >= 1.")
        if self.batch_size > self.max_batch_size:
            object.__setattr__(self, "batch_size", self.max_batch_size)
        if self.max_length < 32 or self.max_length > 512:
            raise ValueError("max_length must be within [32, 512].")
        if self.timeout_seconds <= 0.0:
            raise ValueError("timeout_seconds must be > 0.")
        if self.max_pairs_per_call < 1:
            raise ValueError("max_pairs_per_call must be >= 1.")
        for prob_name in ("min_entailment_prob", "min_contradiction_prob", "min_margin"):
            val = getattr(self, prob_name)
            if not (0.0 <= val <= 1.0):
                raise ValueError(f"{prob_name} must be within [0.0, 1.0], got {val}.")


@dataclass(frozen=True)
class NLIPrediction:
    """Structured outcome for a single (premise, hypothesis) NLI evaluation."""

    premise: str
    hypothesis: str
    label: str  # "entailment" | "contradiction" | "neutral" | "abstained" | "uncertain"
    status: str  # "OK" | "ABSTAINED_DEGRADED" | "UNCERTAIN"
    reason: Optional[str] = None
    probabilities: dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0
    margin: float = 0.0
    truncated: bool = False
    latency_ms: float = 0.0
    device_used: str = "none"


@runtime_checkable
class NLIBackend(Protocol):
    """Protocol for pluggable local NLI model backends."""

    @property
    def is_loaded(self) -> bool: ...

    def is_available(self) -> tuple[bool, Optional[str]]: ...

    def resolve_device(self, requested: str) -> str: ...

    def predict_proba(
        self,
        pairs: Sequence[tuple[str, str]],
        *,
        max_length: int,
        device: str,
        timeout_seconds: float,
    ) -> list[dict[str, float]]: ...


def _resolve_hf_hub_cache_dir() -> Path:
    hub_env = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if hub_env:
        return Path(hub_env).expanduser()
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _has_model_files(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    has_config = (directory / "config.json").is_file()
    has_weights = (directory / "model.safetensors").is_file() or (directory / "pytorch_model.bin").is_file()
    return has_config and has_weights


def find_local_nli_model_path(model_id: str, local_model_dir: Optional[str] = None) -> Optional[Path]:
    """Locate cached local NLI weights without making any network request."""
    if local_model_dir:
        candidate = Path(local_model_dir).expanduser()
        return candidate if _has_model_files(candidate) else None

    env_dir = os.environ.get("AEKB_G5_NLI_MODEL_PATH")
    if env_dir:
        candidate = Path(env_dir).expanduser()
        if _has_model_files(candidate):
            return candidate

    direct = Path(model_id)
    if direct.is_dir() and _has_model_files(direct):
        return direct

    hub_dir = _resolve_hf_hub_cache_dir()
    repo_slug = f"models--{model_id.replace('/', '--')}"
    snapshots_dir = hub_dir / repo_slug / "snapshots"
    if snapshots_dir.is_dir():
        for snap in sorted(snapshots_dir.iterdir()):
            if _has_model_files(snap):
                return snap
    return None


class LocalTransformersNLIBackend:
    """Lazy, strictly offline HuggingFace Transformers NLI backend."""

    def __init__(self, config: NLIConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._tokenizer: Any = None
        self._model: Any = None
        self._torch: Any = None
        self._id2label: dict[int, str] = dict(DEFAULT_ID2LABEL)
        self._loaded_device: str = "cpu"
        self._loaded_path: Optional[Path] = None

    @property
    def is_loaded(self) -> bool:
        return self._model is not None and self._tokenizer is not None

    def is_available(self) -> tuple[bool, Optional[str]]:
        if self._config.local_files_only:
            cached = find_local_nli_model_path(self._config.model_id, self._config.local_model_dir)
            if cached is None:
                return False, "model_not_cached_locally"
        if importlib.util.find_spec("torch") is None or importlib.util.find_spec("transformers") is None:
            return False, "dependency_missing"
        if self._config.device == "cuda":
            torch_mod = importlib.import_module("torch")
            if not torch_mod.cuda.is_available():
                return False, "cuda_unavailable"
        return True, None

    def resolve_device(self, requested: str) -> str:
        if requested in {"cpu", "cuda"}:
            return requested
        if importlib.util.find_spec("torch") is None:
            return "cpu"
        torch_mod = importlib.import_module("torch")
        return "cuda" if torch_mod.cuda.is_available() else "cpu"

    def _ensure_loaded(self, device: str) -> None:
        if self.is_loaded and self._loaded_device == device:
            return
        with self._lock:
            if self.is_loaded and self._loaded_device == device:
                return
            if not self._config.local_files_only:
                raise PermissionError("Network model downloads are disabled in AEKB G5 runtime.")
            local_path = find_local_nli_model_path(self._config.model_id, self._config.local_model_dir)
            if local_path is None:
                raise FileNotFoundError("model_not_cached_locally")

            torch_mod = importlib.import_module("torch")
            transformers_mod = importlib.import_module("transformers")
            auto_tok = getattr(transformers_mod, "AutoTokenizer")
            auto_cls = getattr(transformers_mod, "AutoModelForSequenceClassification")

            if device == "cuda" and not torch_mod.cuda.is_available():
                raise RuntimeError("cuda_unavailable")

            tokenizer = auto_tok.from_pretrained(str(local_path), local_files_only=True)
            model = auto_cls.from_pretrained(str(local_path), local_files_only=True)
            model.eval()
            model.to(device)

            raw_id2label = getattr(getattr(model, "config", None), "id2label", None)
            if isinstance(raw_id2label, dict) and raw_id2label:
                parsed: dict[int, str] = {}
                for k, v in raw_id2label.items():
                    lbl = str(v).strip().lower()
                    if "contradict" in lbl:
                        lbl = "contradiction"
                    elif "entail" in lbl:
                        lbl = "entailment"
                    elif "neutral" in lbl:
                        lbl = "neutral"
                    parsed[int(k)] = lbl
                self._id2label = parsed
            else:
                self._id2label = dict(DEFAULT_ID2LABEL)

            self._torch = torch_mod
            self._tokenizer = tokenizer
            self._model = model
            self._loaded_device = device
            self._loaded_path = local_path

    def predict_proba(
        self,
        pairs: Sequence[tuple[str, str]],
        *,
        max_length: int,
        device: str,
        timeout_seconds: float,
    ) -> list[dict[str, float]]:
        del timeout_seconds  # Enforced by caller thread guard
        self._ensure_loaded(device)
        assert self._torch is not None
        assert self._tokenizer is not None
        assert self._model is not None

        premises = [p for p, _ in pairs]
        hypotheses = [h for _, h in pairs]
        enc = self._tokenizer(
            premises,
            hypotheses,
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors="pt",
        )
        enc = {k: v.to(device) for k, v in enc.items()}
        with self._torch.inference_mode():
            logits = self._model(**enc).logits
            probs = self._torch.softmax(logits, dim=-1).detach().cpu().tolist()

        out: list[dict[str, float]] = []
        for row in probs:
            dist = {lbl: 0.0 for lbl in _CANONICAL_LABELS}
            for idx, val in enumerate(row):
                lbl = self._id2label.get(idx, DEFAULT_ID2LABEL.get(idx, "neutral"))
                if lbl in dist:
                    dist[lbl] = float(val)
            out.append(dist)
        return out


def _truncate_text_pair(premise: str, hypothesis: str, max_length: int) -> tuple[str, str, bool]:
    """Bounded word-budget truncation prior to tokenization, keeping hypothesis intact."""
    p_clean = " ".join((premise or "").split())
    h_clean = " ".join((hypothesis or "").split())
    # Conservative word-to-wordpiece ratio (~1.35 subwords/word) plus special tokens
    word_budget = max(16, int((max_length - 6) / 1.35))
    h_words = h_clean.split(" ") if h_clean else []
    p_words = p_clean.split(" ") if p_clean else []
    truncated = False

    if len(h_words) > max(8, word_budget // 2):
        h_words = h_words[: max(8, word_budget // 2)]
        h_clean = " ".join(h_words)
        truncated = True

    rem_budget = max(8, word_budget - len(h_words))
    if len(p_words) > rem_budget:
        p_words = p_words[:rem_budget]
        p_clean = " ".join(p_words)
        truncated = True

    return p_clean, h_clean, truncated


def _normalize_probabilities(raw: dict[str, float]) -> dict[str, float]:
    cleaned: dict[str, float] = {}
    for lbl in _CANONICAL_LABELS:
        val = float(raw.get(lbl, 0.0))
        cleaned[lbl] = max(0.0, val)
    total = sum(cleaned.values())
    if total <= 0.0:
        return {lbl: round(1.0 / len(_CANONICAL_LABELS), 6) for lbl in _CANONICAL_LABELS}
    return {lbl: round(cleaned[lbl] / total, 6) for lbl in _CANONICAL_LABELS}


class G5NLIAdapter:
    """Bounded, lazy-loading experimental NLI adapter with safe degraded abstention."""

    def __init__(
        self,
        config: Optional[NLIConfig] = None,
        *,
        backend: Optional[NLIBackend] = None,
    ) -> None:
        self.config = config or NLIConfig()
        self._backend: NLIBackend = backend if backend is not None else LocalTransformersNLIBackend(self.config)

    @property
    def is_loaded(self) -> bool:
        return bool(self._backend.is_loaded)

    def resolve_device(self) -> str:
        return self._backend.resolve_device(self.config.device)

    def check_readiness(self) -> dict[str, Any]:
        """Non-downloading readiness check for local NLI execution."""
        avail, reason = self._backend.is_available()
        cached_path = find_local_nli_model_path(self.config.model_id, self.config.local_model_dir)
        deps_present = (
            importlib.util.find_spec("torch") is not None
            and importlib.util.find_spec("transformers") is not None
        )
        return {
            "model_id": self.config.model_id,
            "local_files_only": self.config.local_files_only,
            "local_cache_present": cached_path is not None,
            "local_cache_path": str(cached_path) if cached_path is not None else None,
            "dependencies_present": deps_present,
            "available": avail,
            "reason": reason,
            "loaded": self.is_loaded,
            "device": self.resolve_device(),
            "batch_size": self.config.batch_size,
            "max_length": self.config.max_length,
            "timeout_seconds": self.config.timeout_seconds,
        }

    def predict(self, premise: str, hypothesis: str) -> NLIPrediction:
        return self.predict_batch([(premise, hypothesis)])[0]

    def predict_batch(self, pairs: Sequence[tuple[str, str]]) -> list[NLIPrediction]:
        """Run bounded batch NLI prediction with timeout and safe abstention fallbacks."""
        if not pairs:
            return []
        if len(pairs) > self.config.max_pairs_per_call:
            raise ValueError(
                f"Batch pair count {len(pairs)} exceeds max_pairs_per_call={self.config.max_pairs_per_call}."
            )

        t_start = time.perf_counter()
        avail, reason = self._backend.is_available()
        if not avail:
            elapsed = round((time.perf_counter() - t_start) * 1000.0, 2)
            return [
                NLIPrediction(
                    premise=p,
                    hypothesis=h,
                    label="abstained",
                    status="ABSTAINED_DEGRADED",
                    reason=reason or "unavailable",
                    latency_ms=elapsed,
                    device_used="none",
                )
                for p, h in pairs
            ]

        target_device = self.resolve_device()
        eff_batch_size = min(self.config.batch_size, self.config.max_batch_size)

        # Preserve order; handle empty inputs per-pair without crashing
        results: list[Optional[NLIPrediction]] = [None] * len(pairs)
        valid_indices: list[int] = []
        valid_pairs: list[tuple[str, str]] = []
        truncated_flags: list[bool] = []

        for idx, (prem, hyp) in enumerate(pairs):
            p_clean, h_clean, was_trunc = _truncate_text_pair(prem, hyp, self.config.max_length)
            if not p_clean or not h_clean:
                results[idx] = NLIPrediction(
                    premise=prem,
                    hypothesis=hyp,
                    label="abstained",
                    status="ABSTAINED_DEGRADED",
                    reason="empty_input",
                    truncated=was_trunc,
                    latency_ms=0.0,
                    device_used="none",
                )
            else:
                valid_indices.append(idx)
                valid_pairs.append((p_clean, h_clean))
                truncated_flags.append(was_trunc)

        for offset in range(0, len(valid_pairs), eff_batch_size):
            batch_pairs = valid_pairs[offset : offset + eff_batch_size]
            batch_indices = valid_indices[offset : offset + eff_batch_size]
            batch_trunc = truncated_flags[offset : offset + eff_batch_size]

            elapsed_so_far = time.perf_counter() - t_start
            rem_timeout = self.config.timeout_seconds - elapsed_so_far
            if rem_timeout <= 0.0:
                for idx, (p_orig, h_orig) in ((i, pairs[i]) for i in batch_indices):
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label="abstained",
                        status="ABSTAINED_DEGRADED",
                        reason="timeout",
                        latency_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
                        device_used=target_device,
                    )
                continue

            b_t0 = time.perf_counter()
            executor = ThreadPoolExecutor(max_workers=1)
            try:
                fut = executor.submit(
                    self._backend.predict_proba,
                    batch_pairs,
                    max_length=self.config.max_length,
                    device=target_device,
                    timeout_seconds=rem_timeout,
                )
                raw_dists = fut.result(timeout=rem_timeout)
            except FuturesTimeoutError:
                executor.shutdown(wait=False, cancel_futures=True)
                b_ms = round((time.perf_counter() - b_t0) * 1000.0, 2)
                for idx in batch_indices:
                    p_orig, h_orig = pairs[idx]
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label="abstained",
                        status="ABSTAINED_DEGRADED",
                        reason="timeout",
                        latency_ms=b_ms,
                        device_used=target_device,
                    )
                continue
            except FileNotFoundError:
                executor.shutdown(wait=False, cancel_futures=True)
                b_ms = round((time.perf_counter() - b_t0) * 1000.0, 2)
                for idx in batch_indices:
                    p_orig, h_orig = pairs[idx]
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label="abstained",
                        status="ABSTAINED_DEGRADED",
                        reason="model_not_cached_locally",
                        latency_ms=b_ms,
                        device_used="none",
                    )
                continue
            except Exception as exc:  # pragma: no cover - defensive guard
                executor.shutdown(wait=False, cancel_futures=True)
                b_ms = round((time.perf_counter() - b_t0) * 1000.0, 2)
                err_reason = "dependency_missing" if isinstance(exc, ImportError) else "inference_error"
                for idx in batch_indices:
                    p_orig, h_orig = pairs[idx]
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label="abstained",
                        status="ABSTAINED_DEGRADED",
                        reason=err_reason,
                        latency_ms=b_ms,
                        device_used=target_device,
                    )
                continue
            else:
                executor.shutdown(wait=True)

            b_ms = round((time.perf_counter() - b_t0) * 1000.0, 2)
            for idx, was_trunc, raw_dist in zip(batch_indices, batch_trunc, raw_dists):
                p_orig, h_orig = pairs[idx]
                dist = _normalize_probabilities(raw_dist)
                ranked = sorted(dist.items(), key=lambda kv: kv[1], reverse=True)
                top_label, top_prob = ranked[0]
                second_prob = ranked[1][1] if len(ranked) > 1 else 0.0
                margin = round(top_prob - second_prob, 6)

                uncertain = margin < self.config.min_margin
                if top_label == "entailment" and top_prob < self.config.min_entailment_prob:
                    uncertain = True
                elif top_label == "contradiction" and top_prob < self.config.min_contradiction_prob:
                    uncertain = True

                if uncertain:
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label="uncertain",
                        status="UNCERTAIN",
                        reason="low_confidence",
                        probabilities=dist,
                        confidence=round(top_prob, 6),
                        margin=margin,
                        truncated=was_trunc,
                        latency_ms=b_ms,
                        device_used=target_device,
                    )
                else:
                    results[idx] = NLIPrediction(
                        premise=p_orig,
                        hypothesis=h_orig,
                        label=top_label,
                        status="OK",
                        reason=None,
                        probabilities=dist,
                        confidence=round(top_prob, 6),
                        margin=margin,
                        truncated=was_trunc,
                        latency_ms=b_ms,
                        device_used=target_device,
                    )

        return [r for r in results if r is not None]


__all__ = [
    "DEFAULT_ID2LABEL",
    "DEFAULT_NLI_MODEL_ID",
    "G5NLIAdapter",
    "LocalTransformersNLIBackend",
    "NLIBackend",
    "NLIConfig",
    "NLIPrediction",
    "find_local_nli_model_path",
]
