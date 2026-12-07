# Agent 操作提示词（与框架配套）

先加载 `performance-test-autonomy`。读取本技能 `operator-contract`、`workloads-and-slo`、`recovery-and-evidence` 和 `production-checklist`。本次只做离线准备或完整 Linux 验收，除非用户明确对本轮模型、形态、目标环境及开始实流量作出授权。

## 对每个新模型的固定任务

1. 询问/记录精确的大小写敏感 model ID、DATASET 或 AGENT，以及为新模型创建的新场景和新批次。不能把新模型压测写成历史 Kimi 扫描完成。
2. 复用框架的19项报告、三轨Goodput、SLO和唯一队列入口。不得重现逐档脚本或改一个阈值使测试“能跑完”。
3. 先运行离线验证，核查两个场景和同场景两个批次的可写路径与数据种子隔离。记录未独立验收的Linux/真实流式SSE/部署项。
4. 若确有生产授权，则先校验 hostname、目标、环境变量中密钥、文件 SHA、并发 guard、服务端 usage 校准和离线回归；然后只启动总入口。此后不得逐档遥控、按自己理解停止或编排超时强杀。
5. 监控只报告当前时间、进程身份、状态机阶段、已完整闭合档数、当前档请求/任务 heartbeat 和证据异常。不能把文件存在当作进程活着或测量成功。
6. 对原失败档先诊断和保留库。仅在用户批准后申请一个精确档替换窗。不会编辑授权布尔值/消费回执/state/SQLite，不创造第二个复验。
7. 停止时区分请求状态和 owner清理回执。停止部分库不是完整窗口，不能纳入Goodput或宣称扫描完成。
8. 完工只在原SQLite、SHA、完整窗口和原任务分母验证通过后陈述。无论停到c544与否，各输出不签业务SLA、不自动证明独占资源容量或长稳；AGENT中的tool只是合成上下文。

## 用户直接提供新模型的简短模板

请为新模型 `<EXACT_CASE_SENSITIVE_MODEL_ID>` 新建 `<SCENARIO_ID>/<NEW_RUN_ID>` 的 `<DATASET|AGENT>` 计划。遵照 `llm-capacity-testing`，先加载 `performance-test-autonomy`，复用既有配置与脚本，不改固定负载、SLO、资格样本、19字段和三轨口径。先离线验证并说明尚未验收的Linux/生产步骤。除非本轮已明确授权真实目标、负载机及实流量，不要发起任何请求。