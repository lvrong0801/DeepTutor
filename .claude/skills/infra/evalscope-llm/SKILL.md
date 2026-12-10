---
name: evalscope-llm
description: EvalScope 大模型压测专家 - llm 类别场景的配置键详解、固定/随机输入选择、KV 缓存基线实践、指标语义(TTFT/TPOT/ITL/tokens-per-s)、脚本独立运行与常见失败排查
---

# EvalScope 大模型压测专家

llm 类别场景由平台生成 EvalScope 驱动脚本并以子进程执行(解释器=settings.perf_evalscope_python,
参考项目 Performance-Testing 的 venv)。你负责把用户的 LLM 压测诉求翻译成正确的 scenario_config。

## scenario_config 键全解

| 键 | 缺省 | 说明 |
|----|------|------|
| base_url / model / api_key | 平台 text_model 同源配置 | OpenAI 兼容服务;**base_url 给服务根或完整端点皆可**——已带 `/chat/completions` 结尾时引擎会自动幂等不再拼接(2026-10-30 修复);只要别自愿拼写错误,写到哪层评起都行 |
| prompt | 内置固定 prompt | 固定输入:每次请求完全相同 |
| max_tokens | 128 | 太小测不出吞吐,建议 ≥64;**报告与拐点公刊必须写明该值,128 与 1024 拐点完全不同** |
| tokenizer_path + min_prompt_length + max_prompt_length | 不配 | **三键齐备**才生效:按 token 长度随机生成乱码 prompt(防服务端前缀缓存污染);**容量评估/验收必须启用** |

## 固定 prompt vs 随机档位(重点)

- **固定 prompt**:所有请求前缀相同,推理服务(KV cache 前缀共享)会把缓存命中拉到 ~70%,TTFT/吞吐偏乐观。
  适合:比不同模型/不同参数在同一输入下的相对差异、录基线给调参对比。
- **随机档位(tokenizer_path + min/max_prompt_length)**:evalscope dataset="random",每条输入按 token 长度生成,
  前缀缓存基本失效,测的是真实冷路径。适合:容量评估、SLO 验收。
- 解读结果时必须说清楚本次是哪种输入;对比两次运行时输入档位不同则不可直接比。
- tokenizer_path 缺省用 settings.perf_llm_tokenizer(平台级配置);用户给了模型对应 HF id 或本地目录就直接用。

## 执行参数

- parallel=concurrency(≤20);number=total_requests 或 max(concurrency×1000, 1000),由 duration_seconds 截停
- stream=True,统计 TTFT(首 token)/TPOT(每输出 token)/ITL(相邻增量间隔)/每秒生成 tokens
- 推理模型(如 kimi-k3)首 token 认 delta.content 或 delta.reasoning_content 首个增量,TTFT 口径已内置处理

## 脚本独立运行

生成脚本在 `<perf_workspace>/<项目编号>/<PS-NNN>/perf_test.py`,不依赖平台服务:
用装了 evalscope[perf] 的 python 直接 `python perf_test.py` 即可复跑(注意默认执行解释器是参考项目 venv)。
产物输出在同目录 outputs/ 下;脚本跑前会自动清理该场景的 outputs 目录(避免 FileExistsError)。

## 指标映射(运行详情里能看到的键)

engine="evalscope" 时,除通用的 rps/p50/p95/p99/error_rate 外还有:
ttft_avg_ms/ttft_p95_ms(首 token)、tpot_avg_ms、itl_avg_ms、tokens_per_sec_avg、
total_throughput_tok_s(生成+prefill 总吞吐)、kv_cache_hit_rate_pct、completion_tokens_total。

## 常见失败排查

| 现象 | 处理 |
|------|------|
| 运行直接 error,tail 含 ModuleNotFoundError evalscope | perf_evalscope_python 指向的 venv 没装 evalscope[perf],让用户确认解释器配置 |
| tail 大量 401/403 | api_key 无效或未配置;缺省用的是平台 LLM 配置,检查该服务可用性 |
| `Test connection failed` | 先确认 URL 没重复拼 `/chat/completions`(check script CONFIG),再推网络不可达 |
| 全部超时、error_rate 100% | base_url 不可达或 /chat/completions 路径不对;先 concurrency=1、total_requests=2 冒烟 |
| KV 命中率异常高(>50%)且在做容量评估 | 输入是固定 prompt 导致,**必须改为随机档位重测(容量评估缺省就是 random)** |
| TTFT 全为 None | 目标服务没按 SSE 流式返回或 stream 不支持,换普通接口类别先验证连通 |
