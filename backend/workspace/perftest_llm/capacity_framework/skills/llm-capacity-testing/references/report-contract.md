# 固定报告合同

## 同一份 JSON 生成四种视图

先由 `state.observations` 和原始 SQLite 重算校验，再生成：

- `report.json`：所有身份、原始观察、SLO、三轨、未证明事项和报告元数据。
- `report.md`：可读结论边界、逐档完整分母、SLO 与 19 项面板。
- `panel_19.csv`：逐档各 19 字段一行的可分析版本。
- `report.html`：同版离线可读页面，不另行编辑指标。

时间窗取计划 `scan.measure_s`，不得复制某个旧项目的 600 或 1800 秒当本轮窗口。

## 固定19字段顺序

1. total_requests
2. successful_requests
3. failed_requests
4. error_rate_pct
5. request_throughput_per_s
6. latency_avg_ms
7. latency_p50_ms
8. latency_p95_ms
9. latency_p99_ms
10. latency_min_ms
11. latency_max_ms
12. ttft_avg_ms
13. ttft_p95_ms
14. generation_rate_tok_per_s
15. output_tokens
16. tpot_avg_ms
17. itl_avg_ms
18. total_tok_per_s
19. kv_cache_hit_pct

吞吐=(输入+输出)/有效窗；生成速率=平均输出 token/平均请求 E2E；ITL 没有用可靠流边界采样时为空，不能拿 TPOT 伪装。TPOT 是从首文本到终流结束时长除以服务端 completion usage，单位为 ms/token。

## 不能被删除的额外信息

- 模型 ID、scene/run、plan SHA、形态、负载、SLO、停止策略、窗口和报告终态。
- 每档请求成功/失败分母；完整自然终任务分母与完整 Goodput 任务数。
- 每档原 SQLite 文件名、SHA、字节数、完整性；原始请求及消息链证据路径。
- 原始 TPM、请求级 Goodput TPM、完整自然任务 Goodput/min 独立列出。
- 资格缺口、SLO 未评估与 SLO 越界的区别；片窗口不可进入 Goodput。
- SLO 是测试目标而非签署 SLA；AGENT 是合成工具上下文不是工具 SLA。
- 缓存观测率、缓存来源/完整性状态，及 AGENT 含 think-time 的任务 E2E 与不含 think-time 的累计模型耗时 p95。二者不可互换为同一 SLO。
- 输出长度偏差 p95 目前仅为观测面板，不是 DATASET Goodput 请求资格过滤条件；RC 的输出长度约束一旦确认须升级独立版本计划，不静默改变现有窗口算法。
- 消息链当前证明摘要及轮间绑定，不声称从其实现全文重建。报告须分列该限制，不能用原 SQLite 完整性替代内容级证明。
- 计划 c544 不代表真实极限；原始平台不等于独占资源或长稳已认证。
- 离在线证据：所有离线示例必须显著标注 `OFFLINE_SIMULATION_NOT_MEASURED`，不得呈现 Kimi-K3.1-Pro 或任何模型的实测结论。

## 停止报告

停止报告保留已完整闭合观察，状态为 `user_stopped`。在途部分档的原 SQLite 保留，但不进入统计观察或 Goodput。停止回执记录属主已清理，与仅提交 stop 请求的 JSON 区分。