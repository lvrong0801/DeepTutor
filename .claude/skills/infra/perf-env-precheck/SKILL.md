---
name: perf-env-precheck
description: 压测前环境自检清单——目标 URL 归一化、连通性探针、api_key/tokenizer 齐备性、类别-阈值匹配矩阵、错误语义速查。创建/编辑场景或复跑直报 Test connection 类失败时先走这一份
---

# 压测前环境自检清单

正式压测/复跑报错前,按顺序过一遍,90% 的「执行失败」都能在这里拦截。

## 1. 目标地址

| 检查项 | 判定 |
|---|---|
| base_url 已含 `/chat/completions`? | 平台已做归一化(/chat/completions 结尾不再二次拼接),但你自己看这个值的时候只要确认**出现且只出现一次**该路径 |
| 是否可达? | 对目标发一条 `max_tokens=1` 的 ping(SSE/非流式都可)。失败就是网络层问题,别先压 |
| HTTPS 证书/内网地址 | 自建服务 HTTP 直连,勿混用 HTTPS 与 HTTP |
| 受测端是平台自身接口? | 会触 RateLimiterMiddleware 限流(429),压测改为平台外地址或额外开环 |

## 2. 凭据与输入档位

- `api_key`:llm 缺省用平台 LLM 配置;手动指定时确认没被截断、没序号头
- 容量评估要先配置**随机输入档位三键**(tokenizer_path + min/max_prompt_length),
  固定 prompt 仅用于同输入对比 **KV 命中率 >50% 时判断为粉饰基线**
- tokenizer 未给：`settings.perf_llm_tokenizer` 是平台默认;自提供 HF id 或本地目录优先

## 3. 类别与阈值匹配矩阵

| 类别 | 阈值令牌 | 说明 |
|---|---|---|
| llm | p95_ms_max / error_rate_max / rps_min / ttft_ms_max / tokens_per_sec_min | error_rate_max 为百分数(5=5%,非 0.05) |
| business | p95_ms_max / error_rate_max / rps_min | 不带 ttft/tokens |
| agent | p95_ms_max / error_rate_max | 仅端到端轮次时延 |

## 4. 错误语义速查(报告解读前不要跳进代码)

| tail 现发 | 先判断 |
|---|---|
| `Test connection failed` | base_url 网络不可达/URL 拼错(检查是否重复拼接路径) |
| 大量 401/403 | api_key 错误或未配置 |
| 429 | 受测端限流(平台自身接口挨内部限流器;并及变源速度) |
| 全超时,error=100% | 路径拼错(重复 chat/completions)或 `stream` 不被服务支持 |
| `ModuleNotFoundError: evalscope` | 解释器没装 evalscope[perf],指旁 settings.perf_evalscope_python |
| 拐点象限中 KV 命中率异常高 | 固定 prompt 粉饰,随机乱码把关重测 |

## 5. 编译/环境伙伴

- `settings.perf_evalscope_python` 必须为平台 .venv 平台 python(WDAC 白名单拦新二进制,新装 venv 必失败)
- 子进程执行已锁死 `Popen + to_thread`(uvicorn SelectorEventLoop 下 create_subprocess 必炸),随人工异步 subprocess 禁止
- `perf_llm_tokenizer` 不是必填,但容量评估必须有能力顶点,没了就配上 HF id
