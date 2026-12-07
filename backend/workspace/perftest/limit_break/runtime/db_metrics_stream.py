"""Closed EvalScope request metrics, with bounded Python memory.

Preserved contracts: completion-time window selection; three request SLOs;
exact input/output/cached-token evidence; direct TPOT response parsing; and
nearest-rank request percentiles. Only rows/scalar execution changes.
"""
from __future__ import annotations

import json
import os
import sqlite3
import statistics
from fractions import Fraction
from tier_runner import _cached_tokens, _response_chunks, _usage_observed


class ExactMean:
    """The same denominator-partitioned exact sum used by statistics.mean."""

    def __init__(self):
        self.partials = {}
        self.count = 0

    def add(self, values):
        for value in values:
            value = float(value)
            try:
                numerator, denominator = value.as_integer_ratio()
            except (OverflowError, ValueError):
                numerator, denominator = value, None
            self.count += 1
            self.partials[denominator] = self.partials.get(denominator, 0) + numerator

    def mean(self):
        if not self.count:
            return None
        if None in self.partials:
            total = self.partials[None]
        else:
            total = sum(Fraction(numerator, denominator)
                        for denominator, numerator in self.partials.items())
        return float(total) / self.count


class Series:
    """Request scalars remain exact; huge ITL sequences are accumulated in SQL."""

    def __init__(self, con, name, in_memory=False):
        self.con, self.name, self.in_memory = con, name, in_memory
        self._batch_mean = None
        self.values = []
        self.count = 0
        self.minimum = None
        self.maximum = None
        if not in_memory:
            # Average each percentile fetch with a single indexed scan instead
            # of an ORDER BY that repeatedly external-sorts the entire series.
            # journal_mode=off means there is no growing rollback journal.
            con.execute(f"create table {name} (value real not null)")
            con.execute(f"create index {name}_value on {name}(value)")


    def add(self, values):
        values = [float(value) for value in values]
        if not values:
            return
        self.count += len(values)
        if self._batch_mean is not None:
            self._batch_mean(values)
        if self.in_memory:
            self.values.extend(values)
        else:
            self.con.executemany(
                f"insert into {self.name} values (?)", ((value,) for value in values))

    def describe(self):
        if not self.count:
            return {"count": 0, "mean": None, "min": None, "max": None,
                    "p50": None, "p95": None, "p99": None}
        mean = None  # Summary supplies the streamed, exact request mean.
        if self.in_memory:
            values = sorted(self.values)
            percentiles = {label: values[min(self.count - 1, int(round(p * (self.count - 1))))]
                           for label, p in (("p50", .5), ("p95", .95), ("p99", .99))}
            mean, low, high = statistics.mean(values), values[0], values[-1]
        else:
            low, high = self.con.execute(
                f"select min(value),max(value) from {self.name}").fetchone()
            percentiles = {}
            for label, p in (("p50", .5), ("p95", .95), ("p99", .99)):
                # Indexed ORDER BY avoids repeated whole-series external sorts.
                percentiles[label] = self.con.execute(
                    f"select value from {self.name} indexed by {self.name}_value order by value limit 1 offset ?",
                    (min(self.count - 1, int(round(p * (self.count - 1)))),)).fetchone()[0]
        return {"count": self.count, "mean": mean, "min": low, "max": high, **percentiles}


class Summary:
    def __init__(self, con, last):
        self.con, self.last = con, last
        self.series = {
            # The four request series can grow to millions of rows. Keep
            # every percentile on the bounded replay DB, not just ITLs.
            "ttft": Series(con, "ttft"),
            "latency": Series(con, "latency"),
            "tpot": Series(con, "tpot"),
            "generation": Series(con, "generation"),
            "itl": Series(con, "itl"),
        }
        self.counts = dict.fromkeys((
            "requests", "success", "input_tokens", "output_tokens", "observed_usage",
            "missing_usage", "observed_cache", "missing_cache", "cached_tokens",
            "direct_tpot", "synthetic_tpot", "goodput", "latency_evidence"), 0)
        self.goodput_input = self.goodput_output = 0
        self.itl_mean = ExactMean()
        # ExactMean stores denominator-partitioned partials, not samples:
        # binary floats have at most 1074 distinct positive denominators.
        self.request_means = {name: ExactMean() for name in
                              ("ttft", "latency", "tpot", "generation")}

    def batch(self, rows):
        if not rows:
            return
        self.counts["requests"] += len(rows)
        self.last = max(self.last or 0, max(row[1] for row in rows))
        values = {name: [] for name in self.series}
        for (_, _, ttft, lat, out, ok, inp, raw_tpot, response, raw_itls) in rows:
            if not ok:
                continue
            self.counts["success"] += 1
            self.counts["input_tokens"] += inp or 0
            self.counts["output_tokens"] += out or 0
            if ttft is not None:
                values["ttft"].append(ttft * 1000)
            if lat is not None:
                values["latency"].append(lat * 1000)
            if raw_tpot is not None:
                tpot = float(raw_tpot)
                self.counts["direct_tpot"] += 1
            elif lat is not None and ttft is not None and (out or 0) > 1:
                tpot = (lat - ttft) / (out - 1)
                self.counts["synthetic_tpot"] += 1
            else:
                tpot = None
            if tpot is not None:
                values["tpot"].append(tpot * 1000)
            if lat is not None and (out or 0) > 0:
                values["generation"].append(out / lat)
            if self.observations is None:
                usage = self.usage_observed(response)
                cache = self.cached_tokens(response)
            else:
                usage, cache = self.observations(response)
            self.counts["observed_usage"] += usage or (inp is not None and out is not None)
            self.counts["missing_usage"] += not usage and (inp is None or out is None)
            self.counts["observed_cache"] += cache is not None
            self.counts["missing_cache"] += cache is None
            self.counts["cached_tokens"] += cache if cache is not None else 0
            try:
                raw_values = json.loads(raw_itls) if isinstance(raw_itls, str) else (raw_itls or [])
                itl = values["itl"]
                if raw_values:
                    # Keep only a bounded change per occurrence; bulk writes avoid
                    # millions of tiny SQL statements without yielding numerics.
                    itl.extend(float(value) * 1000 for value in raw_values)
                    if len(itl) >= 65536:
                        self.series["itl"].add(itl)
                        self.itl_mean.add(itl)
                        del itl[:]
            except (ValueError, TypeError):
                pass
            if (ttft is not None and lat is not None and tpot is not None
                    and inp is not None and out is not None):
                self.counts["latency_evidence"] += 1
            if (ttft is not None and lat is not None and tpot is not None
                    and ttft * 1000 <= (self.slo.get("ttft_p99_ms") or float("inf"))
                    and (self.slo.get("e2e_p95_ms") is None or lat * 1000 <= self.slo["e2e_p95_ms"])
                    and tpot * 1000 <= (self.slo.get("tpot_p99_ms") or float("inf"))):
                self.counts["goodput"] += 1
                self.goodput_input += inp or 0
                self.goodput_output += out or 0
        self.itl_mean.add(values["itl"])
        for name, batch in values.items():
            self.series[name].add(batch)
        rows.clear()


def observe_usage_and_cache(response):
    """Decode each raw chunk stream once, then read both orthogonal measures."""
    usage = None
    for chunk in _response_chunks(response):
        if isinstance(chunk, dict) and isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
    if usage is None:
        return False, None
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = usage.get("cached_tokens")
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens")
    return True, max(0, int(cached)) if cached is not None else None


def _rounded(value, digits=1):
    return round(value, digits) if value is not None else None



def compute_db_metrics(db_path, discard_s=0, measure_s=None, slo=None, wall_t0=None,
                       usage_observed=None, cached_tokens=None, observations=None):
    usage_observed = usage_observed or _usage_observed
    cached_tokens = cached_tokens or _cached_tokens
    # Requested temporary table is independent of the immutable original DB.
    import tempfile
    from pathlib import Path
    temp_root = os.environ.get("LIMIT_METRICS_TMP_ROOT")
    if temp_root is not None and not Path(temp_root).is_dir():
        raise RuntimeError("大库流式重放的显式临时目录不存在，拒绝创建未核验目录")
    directory = Path(tempfile.mkdtemp(prefix="db_metrics_stream_", dir=temp_root))
    def quote_sqlite_string(value):
        return "'" + str(value).replace("'", "''") + "'"
    temp_db = sqlite3.connect(directory / "values.db")
    temp_db.execute("pragma journal_mode=off")
    temp_db.execute("pragma synchronous=off")
    # SQLITE temp_store_directory accepts a quoted literal, not a bound value.
    temp_db.execute("pragma temp_store_directory=" + quote_sqlite_string(directory))
    temp_db.execute("pragma temp_store=file")
    source = None
    try:
        source = sqlite3.connect("file:" + os.path.abspath(db_path) + "?mode=ro", uri=True)
        t0 = source.execute("select min(start_time) from result where "
                            "start_time is not null and completed_time is not null").fetchone()[0]
        if t0 is None:
            return None
        lo = t0 + discard_s
        hi = lo + float(measure_s) if measure_s else None
        cursor = source.execute(
            "select start_time,completed_time,first_chunk_latency,latency,completion_tokens,"
            "success,prompt_tokens,time_per_output_token,response_messages,inter_token_latencies "
            "from result where start_time is not null and completed_time >= ? "
            + ("and completed_time < ? " if hi is not None else "")
            , (lo, hi) if hi is not None else (lo,))
        cursor.arraysize = 256
        summary = Summary(temp_db, None)
        summary.usage_observed, summary.cached_tokens, summary.slo = usage_observed, cached_tokens, slo or {}
        summary.observations = observations
        for name, mean in summary.request_means.items():
            summary.series[name]._batch_mean = mean.add
        while True:
            rows = cursor.fetchmany(256)
            if not rows:
                break
            summary.batch(rows)
        cursor.close()
        if not summary.counts["requests"]:
            return {"window_s": 0.0, "discard_s": discard_s, "measure_s": measure_s,
                    "requests": 0, "insufficient_window": True}
        if hi is not None and summary.last < hi - 5:
            return {"window_s": 0, "discard_s": discard_s,
                    "requests": 0, "insufficient_window": True, "measure_s": measure_s,
                    "window_end_short_s": round(hi - summary.last, 1)}
        original_itls = summary.series["itl"].count
        if not original_itls:
            cursor = source.execute("select latency,completion_tokens from result where success "
                                    "and start_time is not null and completed_time is not null and completed_time >= ? "
                                    + ("and completed_time < ? " if hi is not None else "")
                                    + "and latency is not null and completion_tokens > 0",
                                    (lo, hi) if hi is not None else (lo,))
            for row in iter(lambda: cursor.fetchmany(256), []):
                samples = [(lat * 1000) / out for lat, out in row]
                summary.itl_mean.add(samples)
                summary.series["itl"].add(samples)
            cursor.close()
        temp_db.commit()
        stats = {name: series.describe() for name, series in summary.series.items()}
        # Recover the exact float mean without a huge materialized ITL list.
        stats["itl"]["mean"] = summary.itl_mean.mean()
        for name, mean in summary.request_means.items():
            stats[name]["mean"] = mean.mean()
        # Per-series counts separate real ITL samples from synthetic TPOT fallback.
        n = summary.counts
        success = n["success"]
        span = float(measure_s or max(1, summary.last - lo))
        wall_t0 = float(t0 if wall_t0 is None else wall_t0)
        delta = wall_t0 - t0
        cache_known = n["missing_cache"] == 0
        cache_total = n["cached_tokens"] if cache_known else None
        cache_hit_pct = (round(n["cached_tokens"] * 100 / n["input_tokens"], 4)
                         if cache_known and n["input_tokens"] else None)
        ttft, lat, tpot, gen = (stats[key] for key in ("ttft", "latency", "tpot", "generation"))
        def compare_lat(value):
            return _rounded(value) if lat["count"] else None
        return {
            "window_s": round(span, 1), "t_start": wall_t0,
            "t_steady_start": lo + delta, "t_steady_end": hi + delta if hi is not None else None, "t_end": summary.last + delta,
            "raw_t_start": t0, "raw_t_steady_start": lo, "raw_t_steady_end": hi, "raw_t_end": summary.last,
            "time_origin": "runner_wall_t0_aligned_to_sqlite_min_start",
            "discard_s": discard_s, "measure_s": measure_s, "selection": "completed_in_steady_window",
            "requests": n["requests"], "success": success, "failed_requests": n["requests"] - success,
            "errors": n["requests"] - success,
            "error_rate": round((n["requests"] - success) * 100 / n["requests"], 2),
            "rps": round(n["requests"] / span, 2), "out_tok_per_s": round(n["output_tokens"] / span, 1),
            "in_tok_per_s": round(n["input_tokens"] / span, 1),
            "input_tok_s": round(n["input_tokens"] / span, 1), "tok_s": round(n["output_tokens"] / span, 1),
            "total_tok_s": round((n["input_tokens"] + n["output_tokens"]) / span, 1),
            "total_tok_per_s": round((n["input_tokens"] + n["output_tokens"]) / span, 1),
            "out_tok_total": n["output_tokens"], "in_tok_total": n["input_tokens"],
            "avg_lat_ms": compare_lat(lat["mean"]), "lat_min_ms": compare_lat(lat["min"]),
            "lat_max_ms": compare_lat(lat["max"]), "p50_ms": compare_lat(lat["p50"]),
            "p95_ms": compare_lat(lat["p95"]), "p99_ms": compare_lat(lat["p99"]),
            "ttft_avg_ms": _rounded(ttft["mean"]) if ttft["count"] else None,
            "ttft_p95_ms": _rounded(ttft["p95"]) if ttft["count"] else None,
            "ttft_p99_ms": _rounded(ttft["p99"]) if ttft["count"] else None,
            "lat_p95_ms": compare_lat(lat["p95"]), "lat_p99_ms": compare_lat(lat["p99"]),
            "e2e_p95_ms": compare_lat(lat["p95"]), "e2e_p99_ms": compare_lat(lat["p99"]),
            "tpot_avg_ms": _rounded(tpot["mean"], 2) if tpot["count"] else None,
            "itl_avg_ms": _rounded(stats["itl"]["mean"], 2) if stats["itl"]["count"] else None,
            "tpot_samples": tpot["count"],
            "tpot_source": ("逐请求 time_per_output_token" if n["direct_tpot"] == success else
                            "混合：直采 TPOT + 可复算的 (latency-TTFT)/(output_tokens-1) 补充"),
            "itl_source": ("逐请求 inter_token_latencies" if original_itls else
                           "E2E latency/output_tokens 复算，非原始 ITL 序列"),
            "itl_samples": stats["itl"]["count"],
            "cache_usage_observed": bool(success) and n["observed_usage"] == success,
            "usage_observed_success": n["observed_usage"], "usage_missing_success": n["missing_usage"],
            "cache_usage_observed_success": n["observed_cache"],
            "cache_usage_missing_success": n["missing_cache"],
            "cache_observed_input_tokens": (n["input_tokens"] if cache_known else None),
            "latency_evidence_success": n["latency_evidence"],
            "latency_evidence_from_goodput_subset": True,
            "latency_evidence_definition": "same successful-and-stream-complete requests with ttft,tpot,e2e,input_tokens,output_tokens; request SLO eligibility is tracked independently",
            "tpot_p95_ms": _rounded(tpot["p95"], 2) if tpot["count"] else None,
            "tpot_p99_ms": _rounded(tpot["p99"], 2) if tpot["count"] else None,
            "avg_in_tokens": _rounded(n["input_tokens"] / success) if success else None,
            "avg_out_tokens": _rounded(n["output_tokens"] / success) if success else None,
            "avg_out_tok": _rounded(n["output_tokens"] / success) if success else None,
            "gen_rate_tok_s": _rounded(gen["mean"], 2) if gen["count"] else None,
            "kv_cache_hit_pct": cache_hit_pct,
            "cached_tok_total": cache_total, "cache_measurement": ("成功响应缓存 usage 缺失" if not cache_known else
                                  "真实嵌套 usage；与全窗面板口径可能不同"),
            "errors_by_type": {"request_failed": n["requests"] - success},
            "goodput_slo_requests": n["goodput"], "goodput_slo_input_tokens": summary.goodput_input,
            "goodput_slo_output_tokens": summary.goodput_output, "goodput_slo_dimensions": ["ttft", "e2e", "tpot"],
            "goodput_output_tok_s": round(summary.goodput_output / span, 2),
            "goodput_input_tok_s": round(summary.goodput_input / span, 2),
            "goodput_total_tok_s": round((summary.goodput_input + summary.goodput_output) / span, 2),
        }
    finally:
        if source is not None:
            source.close()
        temp_db.close()
        # WorkBuddy Windows may virtualize temporary-directory recycling.
        # Use an OS descriptor close only for this code-owned directory too.
        directory.joinpath("values.db").unlink(missing_ok=True)
        directory.rmdir()
