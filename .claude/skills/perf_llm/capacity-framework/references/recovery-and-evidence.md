# 原证据与一次性替换窗合同

## 永久保留原记录

每个档生成独立 `c{并发}_a{attempt}.sqlite`、授权 JSON 和完整观测。不得覆盖中间库、原失败请求、自然任务分母或日志。`requests`、`tasks`、`task_chains`、`metadata` 四张表共同构成验收对象。

- 库中 metadata 绑定 plan SHA、scene/run、模型 ID、形态、并发、attempt。
- 请求含真实 response ID、usage、SSE SHA、响应文本 SHA、轮次和毛错误分类。
- 任务含已完成/所需轮数、任务起止、E2E、技术完成与自然终窗归属，不混同。
- 消息链快照只存角色、工具标识、服务响应 ID 和内容 SHA 等摘要；读库端可核对轮序、历史响应摘要、工具位置和 chain 聚合 SHA，**没有全文，不能独立重建完整请求体或重放五轮内容**。
- 每轮失败须保留原请求身份、错误分类、HTTP 状态、脱敏 usage、终流事实与墙钟；失败诊断与请求行以 SHA/字节数及 task/turn/model 身份绑定，不能把显式空时间写入非空 SQLite 时间列；失败空响应文本显式保存空串 SHA。
- 缓存 `cached_tokens=NULL` 对应 `unknown`，不补零。观测率分母为成功请求；命中率分母仅为有观测的成功请求输入 token；Usage 字段不是独立 KV 冷热认证。
- AGENT 同时保存含 think-time 的任务 E2E 与不含 think-time 的累计模型耗时及其 p95。当前锁定 SLO 仍使用前者，RC 最终选择另行通知，不能在运行中换口径。

SQLite 终库须 `PRAGMA integrity_check=ok`；文件夹与 state 中保存 SHA 和字节数。采样期用 WAL 支持只读 heartbeat；所有 worker 和采样线程结束后，owner 检查点并切为 `journal_mode=DELETE` 再关闭，避免 Windows 只读读者重新产生零字节 WAL/SHM。不得在仍有 worker 时提前关库，也不得把清空 sidecar 当作原库的替代。任何重算不一致、篡改、消息轮次缺失、usage 缺失都是证据异常，不是可自动忽略的请求错误。

## 失败保持

运行器异常或无效窗口后没有默认重试。`execution_failed` 和 `evidence_held` 都防止队列自动产生新请求。用户明确停止仍可让同一属主收敛并封存现有证据，而不会启动下一档。故障在签发授权但 Audit 尚未建立时没有可复测的原档，不得凭空制造一个恢复点；先修基础设施并从新计划开始或采用另行批准的用户停止。

## 一次复验

父档失败诊断完成后，评审者为一个精确并发签发一次授权。可授权的保持态包括 `execution_failed` 和明确 `hold_diagnose` 的 `evidence_held`；资格不足的 `hold_evidence` 不得借异常复验补样本。子目录：`<parent>/reverify/c<conc>/<scenario_id>/<run_id>/`。

1. 原子 `authorize-reverify`：父锁保护，记录原失败目录中 `.sqlite/.json/.jsonl` 的 SHA+字节数。
2. 子 `run`：取得父子锁，验证父正在等待这个档，重验原文件 SHA，写不可变 `authorization_consumed.json`。
3. 仅执行原失败的精确档 attempt 1，不重放扫描首档、不继承父 observations。
4. 父 `run`：仅在子 `completed_boundary` 且只有一份无资格缺口的完整观察后，重新读库重算与核 SHA，写 `parent_acceptance.json`。
5. 父恢复到自己的状态机，后续继续自然升档或合规停止；不由 Agent 遥控。

不得修改授权 `consumed` 跳消费，也不得伪造 consumption/acceptance。子失败后是 `execution_failed`，阻止同父子第二次自动替换。用户停止的复验不得由父静默接纳。

## 为什么拒绝那些“看起来修好”的办法

- 手工把 state 的 gaps 清空：与原 request/task 聚合并重算冲突。
- 替换原 SQLite：字节数或 SHA 会变，阻止消费和接纳。
- 多次给同档发复验：一次授权已记录，不可重复取得。
- 把 DATASET 阈值放到 AGENT：形态和 profile 强绑定，计划校验拒绝。
- 到达 c544 后说“已达极限”：计划边界只能证明已走完配置的测量。