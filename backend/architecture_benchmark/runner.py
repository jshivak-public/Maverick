"""Controlled benchmark runner with batching, retry, rate limiting, caching, and persisted results."""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Iterable, Mapping

from architecture.electronic_engine import run_electronic_engine
from architecture.first_pass_defaults import apply_first_pass_engineering_defaults
from domain.system_model import commit_system_model

from .manifest import build_manifest
from .reference_architecture import build_reference_architecture
from .scoring import score_architecture
from .taxonomy import LEVELS, SCORE_CATEGORIES, taxonomy_document

BENCHMARK_VERSION = "1000.1"
PIPELINE_VERSION = "multidisciplinary-canonical-v6.4"


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _mean(values: Iterable[float]) -> float:
    values = list(values)
    return round(sum(values) / len(values), 2) if values else 0.0


class RateLimiter:
    def __init__(self, requests_per_minute: float = 0.0):
        self.interval = 60.0 / requests_per_minute if requests_per_minute and requests_per_minute > 0 else 0.0
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self.lock:
            now = time.monotonic()
            delay = self.interval - (now - self.last)
            if delay > 0:
                time.sleep(delay)
            self.last = time.monotonic()


class ArchitectureBenchmarkRunner:
    def __init__(
        self,
        output_dir: str | Path,
        *,
        mode: str = "offline",
        batch_size: int = 25,
        workers: int = 1,
        retries: int = 2,
        requests_per_minute: float = 0.0,
        use_cache: bool = True,
        inject_fault_rate: int = 5,
        repair_mode: str = "canonical_only",
    ) -> None:
        if mode not in {"offline", "live"}:
            raise ValueError("mode must be offline or live")
        self.output_dir = Path(output_dir)
        self.cache_dir = self.output_dir / "cache"
        self.results_dir = self.output_dir / "results"
        self.mode = mode
        self.batch_size = max(1, int(batch_size))
        self.workers = max(1, int(workers))
        self.retries = max(0, int(retries))
        self.rate_limiter = RateLimiter(requests_per_minute)
        self.use_cache = bool(use_cache)
        self.inject_fault_rate = max(0, int(inject_fault_rate))
        if repair_mode not in {"canonical_only", "electronic_engine"}:
            raise ValueError("repair_mode must be canonical_only or electronic_engine")
        self.repair_mode = repair_mode
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, case: Mapping[str, Any]) -> Path:
        return self.cache_dir / f"{case['architecture_id']}.json"

    def _cache_key(self, case: Mapping[str, Any]) -> str:
        return _fingerprint({
            "benchmark_version": BENCHMARK_VERSION,
            "pipeline_version": PIPELINE_VERSION,
            "mode": self.mode,
            "case": case,
            "inject_fault_rate": self.inject_fault_rate,
            "repair_mode": self.repair_mode,
        })

    def _read_cache(self, case: Mapping[str, Any]) -> dict[str, Any] | None:
        if not self.use_cache:
            return None
        path = self._cache_path(case)
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if value.get("cache_key") != self._cache_key(case):
            return None
        value["cache_hit"] = True
        return value

    def _write_cache(self, case: Mapping[str, Any], value: Mapping[str, Any]) -> None:
        payload = dict(value)
        payload["cache_key"] = self._cache_key(case)
        payload["cache_hit"] = False
        self._cache_path(case).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _run_offline_case(self, case: Mapping[str, Any]) -> dict[str, Any]:
        inject_fault = bool(self.inject_fault_rate and int(case["sequence"]) % self.inject_fault_rate == 0)
        before_architecture = build_reference_architecture(case, include_extensions=False, inject_fault=inject_fault)
        after_candidate = build_reference_architecture(case, include_extensions=True, inject_fault=inject_fault)

        before = score_architecture(before_architecture, case, canonical=False)
        defaulted = apply_first_pass_engineering_defaults(after_candidate)
        engine: Mapping[str, Any] = {}
        if self.repair_mode == "electronic_engine":
            engine = run_electronic_engine(defaulted)
            improved_architecture = deepcopy(engine.get("architecture") or defaulted)
        else:
            # The 1,000-case corpus primarily measures interpretation,
            # multidisciplinary canonicalization, cross-domain validation, and
            # scoring. Full electronic repair remains available as a slower
            # representative/stress mode and is exercised by focused tests.
            improved_architecture = deepcopy(defaulted)
        system_model, diagnostics = commit_system_model(improved_architecture)
        improved_architecture["system_model"] = system_model
        improved_architecture["system_model_diagnostics"] = diagnostics
        after = score_architecture(improved_architecture, case, canonical=True)

        return {
            "architecture_id": case["architecture_id"],
            "sequence": case["sequence"],
            "mode": "offline_deterministic_reference",
            "repair_mode": self.repair_mode,
            "fault_injected": inject_fault,
            "fault_metadata": before_architecture.get("fixture_mutation"),
            "before": before,
            "after": after,
            "score_delta": round(after["score"] - before["score"], 1),
            "electronic_engine_status": engine.get("design_status") or engine.get("status") or "not_run",
            "deterministic_repair_count": len(engine.get("repairs") or engine.get("repair_provenance") or []),
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }

    def _run_live_case(self, case: Mapping[str, Any]) -> dict[str, Any]:
        self.rate_limiter.wait()
        from architecture.service import ask_llm_for_architecture

        stages: list[dict[str, Any]] = []
        envelope = ask_llm_for_architecture(
            [{"role": "user", "content": case["prompt"]}],
            {},
            progress=lambda stage, **metadata: stages.append({"stage": stage, **metadata}),
        )
        architecture = envelope.get("architecture") if isinstance(envelope, Mapping) else None
        if not isinstance(architecture, Mapping):
            raise ValueError("Live generation did not return an architecture mapping")
        score = score_architecture(architecture, case, canonical=bool(architecture.get("system_model")))
        return {
            "architecture_id": case["architecture_id"],
            "sequence": case["sequence"],
            "mode": "live_model",
            "before": None,
            "after": score,
            "score_delta": None,
            "progress_stages": stages,
            "design_status": envelope.get("design_status") or envelope.get("status"),
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }

    def _run_case(self, case: Mapping[str, Any]) -> dict[str, Any]:
        cached = self._read_cache(case)
        if cached is not None:
            return cached
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                result = self._run_offline_case(case) if self.mode == "offline" else self._run_live_case(case)
                result["attempts"] = attempt + 1
                result["error"] = None
                self._write_cache(case, result)
                return result
            except Exception as error:  # case isolation is intentional
                last_error = error
                if attempt < self.retries:
                    time.sleep(min(2 ** attempt, 8))
        failure = {
            "architecture_id": case["architecture_id"],
            "sequence": case["sequence"],
            "mode": self.mode,
            "before": None,
            "after": None,
            "score_delta": None,
            "attempts": self.retries + 1,
            "error": repr(last_error),
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        self._write_cache(case, failure)
        return failure

    def run(self, cases: list[Mapping[str, Any]] | None = None, *, limit: int | None = None) -> dict[str, Any]:
        cases = list(cases or build_manifest())
        if limit is not None:
            cases = cases[: max(0, int(limit))]
        started = time.time()
        results: list[dict[str, Any]] = []
        for batch_start in range(0, len(cases), self.batch_size):
            batch = cases[batch_start:batch_start + self.batch_size]
            if self.workers == 1 or self.mode == "live":
                batch_results = [self._run_case(case) for case in batch]
            else:
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    futures = {pool.submit(self._run_case, case): case for case in batch}
                    batch_results = [future.result() for future in as_completed(futures)]
            results.extend(batch_results)
            results.sort(key=lambda item: int(item.get("sequence") or 0))
            self._persist_partial(results)
        summary = summarize_results(
            results,
            cases,
            mode=self.mode,
            elapsed_seconds=time.time() - started,
            repair_mode=self.repair_mode,
        )
        self._persist_final(results, summary)
        return {"results": results, "summary": summary}

    def _persist_partial(self, results: list[Mapping[str, Any]]) -> None:
        path = self.results_dir / "partial_results.jsonl"
        path.write_text("\n".join(json.dumps(item, separators=(",", ":")) for item in results) + "\n", encoding="utf-8")

    def _persist_final(self, results: list[Mapping[str, Any]], summary: Mapping[str, Any]) -> None:
        (self.results_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        (self.results_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        (self.results_dir / "report.md").write_text(render_report(summary), encoding="utf-8")


def _aggregate_score(results: list[Mapping[str, Any]], key: str) -> dict[str, Any]:
    valid = [item[key] for item in results if isinstance(item.get(key), Mapping)]
    return {
        "count": len(valid),
        "mean_score": _mean(item["score"] for item in valid),
        "pass_count": sum(bool(item.get("passed")) for item in valid),
        "pass_rate_percent": round(100 * sum(bool(item.get("passed")) for item in valid) / len(valid), 1) if valid else 0.0,
        "mean_category_scores": {category: _mean(item["category_scores"][category] for item in valid) for category in SCORE_CATEGORIES},
        "severity_counts": dict(sum((Counter(item.get("severity_counts") or {}) for item in valid), Counter())),
    }


def summarize_results(
    results: list[Mapping[str, Any]],
    cases: list[Mapping[str, Any]],
    *,
    mode: str,
    elapsed_seconds: float,
    repair_mode: str = "canonical_only",
) -> dict[str, Any]:
    case_by_id = {case["architecture_id"]: case for case in cases}
    valid_results = [item for item in results if not item.get("error") and isinstance(item.get("after"), Mapping)]
    failures = [item for item in results if item.get("error")]
    by_level: dict[str, Any] = {}
    by_category: dict[str, Any] = {}
    for level in range(1, 8):
        members = [item for item in valid_results if int(case_by_id[item["architecture_id"]]["complexity_level"]) == level]
        by_level[str(level)] = {"before": _aggregate_score(members, "before"), "after": _aggregate_score(members, "after"), "count": len(members)}
    categories = sorted({case["system_category"] for case in cases})
    for category in categories:
        members = [item for item in valid_results if case_by_id[item["architecture_id"]]["system_category"] == category]
        by_category[category] = {"before": _aggregate_score(members, "before"), "after": _aggregate_score(members, "after"), "count": len(members)}

    before_rule_counts: Counter[str] = Counter()
    after_rule_counts: Counter[str] = Counter()
    severe: list[dict[str, Any]] = []
    for item in valid_results:
        for issue in (item.get("before") or {}).get("issues", []):
            before_rule_counts[issue.get("rule_id") or issue.get("failure_type")] += 1
        for issue in item["after"].get("issues", []):
            after_rule_counts[issue.get("rule_id") or issue.get("failure_type")] += 1
            if issue.get("severity") in {"blocker", "critical"}:
                severe.append(issue)
    severe.sort(key=lambda issue: (0 if issue.get("severity") == "blocker" else 1, issue.get("architecture_id"), issue.get("rule_id") or ""))
    weak_categories = sorted(
        ((category, _aggregate_score(valid_results, "after")["mean_category_scores"][category]) for category in SCORE_CATEGORIES),
        key=lambda item: item[1],
    )
    before = _aggregate_score(valid_results, "before")
    after = _aggregate_score(valid_results, "after")
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "mode": mode,
        "repair_mode": repair_mode,
        "methodology": "offline deterministic reference outputs" if mode == "offline" else "live model generation",
        "honesty_note": (
            (
                "Offline mode measures canonical migration, multidisciplinary validators, and scoring against reproducible model-like reference payloads; the full electronic repair engine is not invoked for every corpus item. It does not claim 1,000 live LLM generations."
                if repair_mode == "canonical_only"
                else "Offline mode measures canonical migration, deterministic electronic repair, multidisciplinary validators, and scoring against reproducible model-like reference payloads. It does not claim 1,000 live LLM generations."
            )
            if mode == "offline" else "Live mode invokes the configured architecture model with controlled batching, retry, rate limiting, caching, and per-case isolation."
        ),
        "started_case_count": len(cases),
        "completed_case_count": len(valid_results),
        "error_count": len(failures),
        "elapsed_seconds": round(elapsed_seconds, 2),
        "before": before,
        "after": after,
        "mean_score_delta": round(after["mean_score"] - before["mean_score"], 2),
        "fault_injected_case_count": sum(bool(item.get("fault_injected")) for item in valid_results),
        "deterministic_repair_count": sum(int(item.get("deterministic_repair_count") or 0) for item in valid_results),
        "by_level": by_level,
        "by_system_category": by_category,
        "most_common_failures_before": before_rule_counts.most_common(25),
        "most_common_failures_after": after_rule_counts.most_common(25),
        "most_severe_remaining_failures": severe[:50],
        "weakest_score_categories_after": [{"category": name, "mean_score": score} for name, score in weak_categories],
        "remaining_unsupported_or_weak": [
            "Exact supplier/rating validation when no evidence or datasheet is available",
            "Safety/compliance approval, quantitative hazard analysis, and certified diagnostic coverage",
            "High-speed signal-integrity, EMC, power-integrity, and FPGA timing closure without board/netlist/tool data",
            "Thermal, mechanical, CFD/FEA, and structural proof without geometry, materials, loads, and boundary conditions",
            "Grid interconnection, medical, automotive, aerospace, and defense certification evidence",
        ],
        "highest_value_next_improvements": [
            "Run a stratified live-model sample from every level and compare it against the deterministic reference baseline",
            "Add evidence-backed part/rating retrieval and reject unverifiable exact selections",
            "Add quantitative power, thermal, bandwidth, latency, and reliability budget solvers",
            "Add safety/hazard-analysis objects and standards-specific validation profiles",
            "Add EDA/CAD/netlist/tool feedback so SI, timing, thermal, and mechanical validators can use measured artifacts",
        ],
        "taxonomy": taxonomy_document(),
        "errors": failures[:50],
    }


def render_report(summary: Mapping[str, Any]) -> str:
    before = summary["before"]
    after = summary["after"]
    lines = [
        "# Maverick 1,000-Architecture Benchmark",
        "",
        f"- Version: `{summary['benchmark_version']}`",
        f"- Mode: `{summary['mode']}`",
        f"- Completed: **{summary['completed_case_count']} / {summary['started_case_count']}**",
        f"- Errors isolated: **{summary['error_count']}**",
        f"- Runtime: **{summary['elapsed_seconds']} s**",
        "",
        f"> {summary['honesty_note']}",
        "",
        "## Before and after",
        "",
        "| Metric | Before | After |",
        "|---|---:|---:|",
        f"| Mean score | {before['mean_score']} | {after['mean_score']} |",
        f"| Pass rate | {before['pass_rate_percent']}% | {after['pass_rate_percent']}% |",
        f"| Blockers | {before['severity_counts'].get('blocker', 0)} | {after['severity_counts'].get('blocker', 0)} |",
        f"| Critical | {before['severity_counts'].get('critical', 0)} | {after['severity_counts'].get('critical', 0)} |",
        f"| Major | {before['severity_counts'].get('major', 0)} | {after['severity_counts'].get('major', 0)} |",
        "",
        f"Mean score delta: **{summary['mean_score_delta']:+.2f}** points.",
        f"Deterministic repair transactions recorded: **{summary['deterministic_repair_count']}**.",
        "",
        "## Results by complexity level",
        "",
        "| Level | Cases | Before | After | After pass rate |",
        "|---:|---:|---:|---:|---:|",
    ]
    for level, value in summary["by_level"].items():
        lines.append(f"| {level} | {value['count']} | {value['before']['mean_score']} | {value['after']['mean_score']} | {value['after']['pass_rate_percent']}% |")
    lines.extend(["", "## Most common remaining failures", ""])
    for rule, count in summary["most_common_failures_after"][:15]:
        lines.append(f"- `{rule}`: {count}")
    lines.extend(["", "## Weakest score categories", ""])
    for item in summary["weakest_score_categories_after"][:8]:
        lines.append(f"- `{item['category']}`: {item['mean_score']}")
    lines.extend(["", "## Remaining unsupported or weak categories", ""])
    lines.extend(f"- {item}" for item in summary["remaining_unsupported_or_weak"])
    lines.extend(["", "## Highest-value next improvements", ""])
    lines.extend(f"- {item}" for item in summary["highest_value_next_improvements"])
    return "\n".join(lines) + "\n"
