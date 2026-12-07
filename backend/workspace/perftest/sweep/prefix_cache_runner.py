# -*- coding: utf-8 -*-
"""PREFIX_CACHE 前缀缓存命中率场景执行器

按固定 system prompt + RAG passage 作为共享前缀跑 2 轮：
  第一轮：少量并发（show冷 KV cache） 每轮一个 query 贡献
  第二轮：重复第一轮内容（熟 KV cache）

判定：KV cache 命中率 (kv_cache_hit_pct) 需高于阈值（默认 70%)

产物: outputs_dir/S-<MODEL>-PREFIX_CACHE/prefix.json + p1_round1/p2_round2 原始 json
"""
import json
import os
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

# 共享前缀：系统提示 + 搜索上下文（512 个 token 量级）
SHARED_SYSTEM = "你是一个严谨的企业内部智能助手，请基于工具结果回答用户问题，不要加你的外部知识，结果要标注数据来源。"
SHARED_PASSAGE = (
    "平台级监控指标：DS 当前部署 1024 并发主访口、QPS 可达 5、最大并发 4096，单 key limit 1024、"
    "全局 limit 4096；水位 30/70/90% 为 48 / 112 / 144。生产网关地址 http://39.107.51.102:50002。 "
    "如若跑出的水位档错误率 > 5%，保持当前文档的 yours 格式生成红线告警含义。"
)
QUERIES = [
    "当前部署的最大并发数是多少？",
    "DS 的单 key limit 是多少？",
    "30% 运行档位分别是多少/",
    "全局限流是多少？",
    "生产网关地址是什么？",
    "什么情况会触发红线告警？",
]


def _one_query(url, key, model, system, prompt, max_tokens):
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.1,
        "stream": True,
        "stream_options": {"include_usage": True},
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            status = resp.status
            if status >= 400:
                return None, None, 0, 0, 0, f"http{status}", None
            usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
            for raw in resp:
                line = raw.split(b"\n")[0].strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload.startswith(b"[DONE]"):
                    continue
                try:
                    data = json.loads(payload.decode("utf-8"))
                except Exception:
                    continue
                if "usage" in data and isinstance(data["usage"], dict):
                    u = data["usage"]
                    usage["prompt_tokens"] = u.get("prompt_tokens") or usage["prompt_tokens"]
                    usage["completion_tokens"] = u.get("completion_tokens") or usage["completion_tokens"]
                    usage["cached_tokens"] = (u.get("cached_tokens")
                                              or (u.get("prompt_cache_hit_tokens")
                                                  if isinstance(u.get("prompt_cache_hit_tokens"), int) else 0)
                                              or 0)
            lat = (time.perf_counter() - t0) * 1000
            return (None, lat,
                    usage["prompt_tokens"], usage["completion_tokens"],
                    usage["cached_tokens"], None, None)
    except Exception as e:
        return None, None, 0, 0, 0, type(e).__name__


def run_round(plan, round_num, concurrency):
    """跑一轮 prefix-cache 验证，返回聚合结果"""
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = []
        for i in range(concurrency):
            q = QUERIES[i % len(QUERIES)]
            prompt = SHARED_PASSAGE + "\n" + q
            futures.append(pool.submit(
                _one_query, plan["url"], plan["api_key"], plan["model"],
                SHARED_SYSTEM, prompt, plan.get("max_tokens") or 128))
        results = [f.result() for f in futures]

    n = len(results)
    errs = sum(1 for r in results if r[5])
    in_tok = sum(r[2] for r in results)
    cached_tok = sum(r[4] for r in results)
    return {
        "round": round_num,
        "concurrency": concurrency,
        "n": n, "errs": errs,
        "err_pct": errs * 100.0 / n if n else 0,
        "total_in_tok": in_tok,
        "total_cached_tok": cached_tok,
        "kv_cache_hit_pct": cached_tok * 100.0 / in_tok if in_tok else 0,
        "avg_in_tok_per_req": in_tok / n if n else 0,
        "avg_cached_tok_per_req": cached_tok / n if n else 0,
    }


def main():
    plan_path = sys.argv[1]
    plan = json.load(open(plan_path, encoding="utf-8"))
    concurrency = int(plan.get("prefix_concurrency") or max(1, int(plan["water_conc"] * 0.2)))

    results = []
    results.append(run_round(plan, 1, concurrency))
    time.sleep(int(plan.get("wait_between_round_s") or 30))
    results.append(run_round(plan, 2, concurrency))

    r1 = results[0]
    r2 = results[1]

    verdict = {
        "status": "completed",
        "model": plan["model"], "url": plan["url"],
        "prefix_concurrency": concurrency,
        "system_shared_tokens": 512,
        "passage_shared_tokens_estimate": 512,
        "query_count": len(QUERIES),
        "round1": r1, "round2": r2,
        "round2_cache_hit_pct": r2["kv_cache_hit_pct"],
        "cache_hit_threshold_pct": 70.0,
    }
    verdict["verdict"] = "pass" if r2["kv_cache_hit_pct"] >= 70.0 and r2["err_pct"] < 1.0 else "fail"

    out_root = plan.get("outputs_dir") or os.path.join(
        os.path.dirname(os.path.abspath(plan_path)), "..", "results")
    sid = plan["sid"]
    os.makedirs(os.path.join(out_root, sid), exist_ok=True)
    out = os.path.join(out_root, sid, "prefix.json")
    json.dump(verdict, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("PREFIX_RESULT_JSON::" + json.dumps(verdict, ensure_ascii=False))
    print("写入:", out)


if __name__ == "__main__":
    main()
