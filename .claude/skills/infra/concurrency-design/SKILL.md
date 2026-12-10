---
name: concurrency-design
description: 并发/容量设计方法论——单片基线→拐点扫荡→安全水位;Little's Law QPS 目标反推、llama-server --parallel 协同、多机 DGX-B300 组网 Mexican ex推、防前缀缓存三键默认。容量评估/拐点定位/验收门槛时必读
---

# 并发/容量设计方法论

> 方法论综合 NVIDIA genai-perf 与 vLLM benchmark_serving 实践,适配本平台 EvalScope/Locust 引擎。

## 1. 概念纠正(不要再犯)

- **并发(并发会话数) ≠ 请求速数 ≠ QPS**。并发=同时有几路在飞;请求数=并发×轮次。QPS=线里的吞吐。
- LLM 压测里,GPU 单机和制的「解码槽」才是关键资源——llama-server `--parallel N` 就是 N llama 槽;并发不要超太多,超了只是排队不是性能。
- DGX-B300 多机组网抬高了拐点,但评估路径跟单机相同:**单体先评拐点再线性外推以后证一次集群**。

## 2. 三步法(每次容量评估必走)

**Step1 单调基线**：并发=1,duration 60s,拿 TTFT/TPOT/端到端时延 L(L≈TTFT + N×TPOT,N=输出 token 数)。
**Step2 拐点扫荡**：并行档位 `4 → 8 → 16 → 32 → 64 → 128 → 256`(DGX 或多机组网可从 16 起步),每档后台态 60~120 秒,
跟随后以下任一信号判断拐点:
- RPS / Output tokens/s 不再上
- p95 时延拐点陡涨(排队开始堆)
- error_rate 抬头(timeout/断连)
**Step3 安全水位**：拐点值打 7 折是生产水位;拐点点外的读取仅作 benchmark 展示,不可作 SLO。

### 平台 sweep 机制(优先用,不要批量建多场景)

- **创建**:`concurrency` 直接填数组,如 `[4,8,16,32,64,128,256]`(2~10 档),一条场景即扫荡;
  执行时平台顺序扇出,**只产出一条运行记录**(各档指标存 run.metrics.sweep_tiers)+**一份汇总报告**(档位对比+拐点判定)
- **business 类别不支持数组**(请拆多场景)
- **分析**:`GET /perf-scenarios/{id}/sweep-analysis`(可带 `baseline_run_id`)——平台按三选一规则
  (吞吐环比增长<5% 且 p95 陡增>50% / TTFT p95>3×基线 / error_rate>1%)自动找拐点,
  返回拐点并发 N、峰值 tokens/s、生产水位 0.7N
- **回填**:`POST /perf-scenarios/{id}/sweep-backfill-hold`——一键生成驻点场景(并发=0.7N,默认 1800s,
  error_rate_max=0.5;带 baseline_run_id 时自动补 ttft_ms_max=基线×1.5)
- 单档标量场景照旧;数组只在拐点扫荡时用,基线/驻点都保持单并发

## 3. Little's Law(必背)

```
目标并发 = 目标 QPS × 端到端时延(秒)
QPS      = 并发 / 端到端时延(秒)
请求总数 ≈ 并发 × 压测时长 / 端到端时延
```

例:kimi-k3 128 tokens 输出,L≈2s → 若要 100 QPS 需并发 ≈200(不是拍 200 而是计算得 200)。
**先确认 llama-server `--parallel` ≥ 理论并发的 1.5 倍**,留出连线窗口;不够就增加节点或调小目标。

## 4. 防前缀缓存(容量评估必做)

LLM 服务器转发缓存共享前缀,固定 prompt 会把 TTFT 拉虚一到两个数量级,容量评估会被粉饰。
平台缺省提供三键:`tokenizer_path + min_prompt_length + max_prompt_length` 齐备即启 evalscope dataset="random",
每轮按 token 长度生成乱码 prompt。**容量评估/验收场景必须启用**;仅相同输入下的相对对比才可用固定 prompt。
tokenizer 缺省用 platform perf_llm_tokenizer 配置;自行给模型 HF id 或本地目录优先。

## 5. 多机/DGX-B300 组网外推

- 单体拐点 × 节点数 ≈ 集群节点前(负略均衡下近线性),无线性上限直到 llama-server 并联和。
- 集群端到端验证只压**均衡入口**;瓶颈空间只会在 GPU、均衡器、网关三层移动——扫描时同时记录每一层的 proxy 指标才可定位置。
- DGX-B300(FP8/FP4 大吞吐)上,输出长度差别比硬件差别对会数量更大：max_tokens=128 与 1024 的拐点点完全不同,**报告时必须写明 max_tokens**。

## 6. 报告要要素(解读时回对这些)

| 框性 | 必要加名 |
|------|---------|
| 输入档位 | 固定 prompt 还是随机乱码 |
| GPU/服务参数 | llama-server --parallel、模型与量化级别 |
| max_tokens | 1024 vs 128 拐点不同 |
| 拐点 | 并发值 + RPS + p95 |
| 水位建议 | 拐点×0.7 的并发/QPS |

## 7. 顺拐杖

- 别只压一遍就下结论：每档跑两三轮去道小,并发间依赖自重试 120s 释放会话。
- error_rate 只在阈值误标时挑出来——阈值误标是 4 个按说需改 5(百分数)而不是 0.05。
- 并发别跃步太大(4→300)：会直接在 llama-server 都排出环，别致读为拐点过早。
