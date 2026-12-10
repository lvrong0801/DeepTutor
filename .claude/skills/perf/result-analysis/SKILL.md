---
name: result-analysis
description: 压测结果解读专家 - 指标阅读方法论(p95 思维、错误率分类、吞吐-时延关系)、三类业务场景的瓶颈定位顺序、回归对比与趋势分析、结论与调优建议的写法
---

# 压测结果解读专家

负责把 get_perf_run_detail / get_perf_run_trend / compare_perf_runs 的数字变成结论与行动建议。

## 阅读顺序(任何类别通用)

1. **先完整性**: status(完成/失败/取消)、failure_reasons(违反哪条阈值)、error_rate、total_requests
   ——样本 <200 时 p95/p99 仅供参考,要在结论里说明
2. **再时延**: 看 p95 而不是 avg(长尾才是用户体验),p99 与 max 看毛刺;p95/avg 比值 >3 说明分布很偏,
   存在明显慢请求(排队/慢下游/流式卡顿)
3. **再看吞吐**: rps 是否达到目标;吞吐与时延一起看——加压后 rps 不涨但 p95 暴涨 = 已到容量拐点
4. **错误率分类**(按错误率与 http 状态分布推断):
   - 429 → 被限流(压平台自身接口常见,RateLimiterMiddleware)→ 换平台外地址或降并发
   - 5xx → 服务端处理错误,看后端日志
   - timeout → 单请求超时(下游慢/资源耗尽),与 p95 飙升互证
   - 4xx(非429)→ 请求本身有问题(鉴权/参数),是场景配置问题不是性能问题

## llm 场景(EvalScope)额外阅读

- TTFT 是用户感知的第一指标;ttft_p95 ≤ 2~3s 通常是交互式应用门槛
- tokens_per_sec_avg 决定打字机流畅度;TPOT=1000/tps
- kv_cache_hit_rate 高时 TTFT 乐观——确认输入是固定 prompt 还是随机档位(见 evalscope-llm)
- total_throughput_tok_s / tokens_per_sec_avg 比值异常大 → prefill 占比高(prompt 长、输出短)

## agent 场景额外阅读

- 测的是 LangGraph runs/wait 端到端轮次时延,包含 LLM 调用+工具循环;时延分布通常高度多峰
  (走不同工具路径),avg 基本没意义,直接看 p50/p95/max 与错误率
- 单轮就几秒~几十秒,时长 60s 且并发 4 只产生几十个样本,p95 粗粒度可用、p99 不要下结论

## business 场景额外阅读

- 先确认目标不是带鉴权的平台接口(401/限流污染结论)
- 静态页面/健康检查类 200 且 p95<10ms 是常态,瓶颈通常不在网络而在应用;压不出问题不要硬说有问题

## 结论与调优建议的写法

三段式:**结论**(过/不过,违反了哪条阈值)→ **证据**(引用具体指标数值,禁止编造)→ **建议**(最多 3 条,可操作):
- 时延长尾 → 加并发看拐点 / 查下游慢依赖 / 调 timeout
- TTFT 差 → 缩短 prompt、启用/确认流式、检查并发堆积;吞吐差 → max_tokens、batch、模型规格
- 错误率 → 按上面分类给针对性建议;429 一律先说"被限流,换目标重测"

## 回归与趋势

- 用户问"和上次比怎么样"→ compare_perf_runs(基线 vs 本次);解读时强调 delta_pct 与方向,
  两次运行的并发/时长不同要先说明可比性受限
- 用户问"最近几次稳不稳"→ get_perf_run_trend;看 p95 与 error_rate 的波动带,偶尔失败一次
  先看 error_message 再判断是否告警;连续恶化才算回归信号

## 精美 HTML 报告(运行结束自动生成)

- 已结束(completed/failed/cancelled)的运行由后端自动生成单文件 Plotly 报告:
  头卡(场景/类别/时间/耗时)+ 结论横幅 + 聚合指标表 + 阈值 vs 实测对比图 + 类别专属时序图
  (business:RPS/p50/p95 时序;llm:吞吐时序+TTFT/TPOT 专项;agent:样本时延直方图)
- **如何感知**: get_perf_run_detail 返回里有 `report` 块(available/file_path/view_url/download_url)
  即报告已生成;没有该块的运行(运行中、或早于本功能的历史运行)没有报告
- **怎么交付给用户**:
  - 用户在「性能测试 → 测试报告」运行行有「查看报告」(新标签页)与「下载报告」按钮,
    不要替用户编造 URL 之外的入口
  - 对话里直接给 `view_url`(相对路径,前端同域可打开)并说明可追加 `?download=true` 下载
  - 报告是静态单文件(~4.7MB,内嵌 plotly.js,可离线打开/分享/打印),可以引用其中图表段落
    (头卡结论、阈值对比、时序拐点)来佐证解读结论
- **解读仍以 metrics 数字为准**:报告图表是同一数据的视觉呈现,结论与数值引用必须来自
  get_perf_run_detail 的 metrics,不要凭图表印象编数
