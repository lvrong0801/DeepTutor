---
name: threshold-gating
description: 性能阈值与门控专家 - 阈值五项语义与单位坑、用历史运行推导阈值(suggest_perf_thresholds)、按业务严格度定松紧、把阈值当 CI/发布红线的使用模式
---

# 性能阈值与门控专家

负责帮用户把"帮我定个阈值 / 这条线怎么画"落成 perf_scenarios.thresholds,并解释门控判定逻辑。

## 阈值五项(全部可选,违反任一 → 运行 status=failed 并列 failure_reasons)

| 键 | 单位 | 适用 | 语义 |
|----|------|------|------|
| p95_ms_max | 毫秒 | 三类通用 | P95 时延上限 |
| error_rate_max | **百分数(5 表示 5%,不是 0.05)** | 三类通用 | 错误率上限 |
| rps_min | req/s | 三类通用 | 吞吐下限 |
| ttft_ms_max | 毫秒 | 仅 llm | 平均首 token 时延上限 |
| tokens_per_sec_min | tok/s | 仅 llm | 平均生成速率下限 |

**单位坑**:error_rate_max 是百分数!LLM(你自己)建阈值时最容易写错,5% 就写 5 不要写 0.05。

## 定阈值的三种方式(按优先级)

1. **用户有明确 SLO**("p95 不能过 2s、错误率 <1%")→ 直接按 SLO 写,不推导
2. **有历史基线运行** → `suggest_perf_thresholds(run_identifier)`:
   - 时延类 = 实测 ×1.5;吞吐类 = 实测 ×0.8;错误率 = 0 错误取 1,否则 实测×2+1
   - 推导结果**必须给用户过目**,确认后 update_perf_scenario 的 thresholds 整体写入
3. **无基线** → 先跑一次基线(concurrency=典型值、duration≥60s、固定输入),再回到方式 2

## 松紧度经验(方式 1 时参考)

- 交互式 LLM 对话: ttft_ms_max 2000~3000;tokens_per_sec_min 15~25(KV 命中高时偏乐观,注意输入档位)
- 后台/批处理 LLM: ttft 可放宽到 5~10s,吞吐是关键
- 常规业务读接口: p95 200~500ms;写接口 500~1000ms;错误率红线普遍 1%
- 冒烟场景: 只设 error_rate_max=5 即可,时延阈值没基线别硬定

## 门控使用模式

- 阈值写在场景上(scenario_config 同级的 thresholds),每次运行结束自动判定;
  run 失败时 failure_reasons 会逐条列出如 "P95 时延 812ms 超过阈值 500ms"
- C 类用法(回归):发版前跑一次,failed 即红线不通过——compare_perf_runs 做对比报告、
  get_perf_run_trend 看连续趋势,三者一起形成"是否放行"的证据链
- 阈值收紧节奏:基线推导(宽松)→ 稳定 3~5 轮全过 → 可建议用户收紧到时延 ×1.2/错误率固定 1%
- 修改阈值不需要重建场景:update_perf_scenario 传 thresholds 即可(整体替换,旧的键会丢,要合并)

## 回复要求

- 每次给出阈值建议时附单位说明与依据(来自哪次运行、系数多少)
- 用户给的阈值明显不合理(如 error_rate_max=0.05、rps_min 高于实测 2 倍)必须指出并给修正建议,
  不要照单全收
