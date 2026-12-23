"""GPU-first model estimates and display math.

Catalog selection is not runtime loading: checking several downloads must not
sum their VRAM. Only the inspected model is projected on the GPU budget.
"""
from __future__ import annotations

import math

DEFAULT_CONTEXT = 4096


def fit_for(tag, fallback_gib, analysis=None):
    rows = (analysis or {}).get("models") or {}
    row = rows.get(str(tag).casefold())
    try:
        fallback = float(fallback_gib)
        if not math.isfinite(fallback) or fallback <= 0:
            fallback = None
    except (TypeError, ValueError):
        fallback = None
    if not row:
        return {
            "need_gib": fallback, "mode": "unknown", "fit": "unknown",
            "source": "catalogue" if fallback is not None else "unknown",
            "tps": None, "quant": "", "context": None,
        }
    # In offload modes memory_required_gb is a combined memory estimate,
    # not a per-GPU VRAM measurement. Do not label it as GPU consumption.
    # llmfit can choose a quantization different from the installed Ollama
    # artifact. Do not allow an optimistic llmfit estimate to undercut the
    # catalogue's resident-memory safety estimate.
    gpu_need = (max(row["memory_gb"], fallback or 0.0)
                if row["mode"] == "gpu" else None)
    return {
        "need_gib": gpu_need,
        "total_memory_gib": row["memory_gb"],
        "mode": row["mode"],
        "fit": row["fit"], "source": "llmfit",
        "tps": row.get("tps"), "quant": row.get("quant", ""),
        "context": row.get("context"),
    }


def with_local(estimate, local, context=None):
    """Prefer the estimate read from the model's own GGUF file when there is one.

    ``local`` holds the parts from ``core.models.gguf.estimate``. The file on
    disk is the artifact Ollama will load, so it beats both LLMfit (which may
    assume another quantization) and the catalogue's rounded figure. Speed
    and fit hints from LLMfit are kept beside it.
    """
    if not local:
        return estimate
    from core.models.gguf import at_context
    parts = at_context(local, context)
    merged = dict(estimate or {})
    merged.update({
        "need_gib": parts["need_gib"], "mode": "gpu", "source": "gguf",
        "weights_gib": parts["weights_gib"], "kv_gib": parts["kv_gib"],
        "runtime_gib": parts["runtime_gib"], "context": parts["context"],
        "max_context": parts.get("max_context"), "local": local,
    })
    return merged


def estimate_for(snapshot, tag, fallback_gib, context=None):
    """One model's estimate from a ``gpu_advisor_snapshot`` at ``context`` tokens.

    A model on disk is re-estimated from its own GGUF numbers; nothing is read
    again. Others keep their LLMfit or catalogue figure.
    """
    estimates = (snapshot or {}).get("estimates") or {}
    estimate = estimates.get(tag)
    if estimate is None and tag:
        wanted = str(tag).casefold()
        estimate = next((row for name, row in estimates.items()
                         if str(name).casefold() == wanted), None)
    if estimate is None:
        estimate = fit_for(tag, fallback_gib)
    return with_local(estimate, estimate.get("local"), context)


def is_loaded(snapshot, tag):
    """Whether Ollama reported this model as already in memory."""
    snapshot = snapshot or {}
    return bool(snapshot.get("loaded_known") and tag and str(tag).casefold() in {
        str(name).casefold() for name in snapshot.get("loaded_tags", ())})


def load_state(values, estimate):
    """How a ``projection`` reads as one word for a model list.

    'loaded'  already in memory
    'fits'    fits in what is free now
    'busy'    fits this GPU, but not beside what is using it now
    'over'    larger than this GPU: part of it would run on the CPU
    'unknown' no GPU reading or no estimate
    """
    if not values.get("available"):
        return "unknown"
    if values["already_loaded"]:
        return "loaded"
    need = values["need_gib"]
    if need is None:
        return "over" if estimate.get("mode") in ("offload", "cpu") else "unknown"
    if not values["over_capacity"]:
        return "fits"
    return "busy" if need <= values["total_gib"] - values["reserve_gib"] else "over"


def projection(gpu, estimate, *, same_model_loaded=False):
    """Return percentages of one GPU, without doubling loaded model weights.

    The used number is a measured GPU figure. Predicted usage is an estimate
    for an *additional* model, not a claim about per-process memory ownership.
    If the selected model is already loaded, its consumption is included in
    measured usage. We cannot subtract it without reliable per-process data.
    """
    if not gpu:
        return {"available": False, "reason": "GPU VRAM 정보를 확인할 수 없음"}
    total = float(gpu["total_gib"])
    free = float(gpu["free_gib"])
    if not (math.isfinite(total) and total > 0 and math.isfinite(free)):
        return {"available": False, "reason": "GPU VRAM 값이 유효하지 않음"}
    free = min(total, max(0.0, free))
    used = total - free
    reserve = max(1.5, total * 0.10)
    need = estimate.get("need_gib")
    need = float(need) if need is not None else None
    if need is not None and (not math.isfinite(need) or need <= 0):
        need = None
    projected = used + (0.0 if same_model_loaded else need or 0.0)
    capacity = max(0.0, free - reserve)
    return {
        "available": True, "total_gib": total, "free_gib": free,
        "used_gib": used, "used_pct": min(100.0, used / total * 100),
        "need_gib": need,
        "need_pct": None if need is None else min(100.0, need / total * 100),
        "projected_gib": projected if need is not None else None,
        "projected_pct": None if need is None else min(100.0, projected / total * 100),
        "over_capacity": None if need is None else (
            False if same_model_loaded else need > capacity
        ),
        "reserve_gib": reserve, "budget_gib": capacity,
        "already_loaded": bool(same_model_loaded),
        "overflow_gib": max(0.0, projected - total),
    }
