---
name: llm-capacity-testing
agent_created: true
description: 可复用的 LLM 固定负载产能扫描、容量寻峰和三轨 Goodput 报告工作流。用于切换模型后复测 DATASET 8K/1K 或 AGENT 五轮合成工具上下文，执行自治阶梯队列、只读巡检、明确停止、失败档单次复验、原 SQLite 证据验收和固定19项面板报告。任何压测/性能测试均需先加载用户级 performance-test-autonomy；本技能不自动授权生产请求，不替代 Linux 与真实网关验收。
---

# LLM 固定形态容量测试

## 强制前置与授权

先加载 `performance-test-autonomy`，再读取项目的环境、模型 ID、并发守卫和报告约定。先区分离线开发、Linux 隔离验证与生产实测。没有本轮明确生产执行授权，只做离线准备、校验和报告，不发探活、校准、冒烟或压测请求。

读取 `references/operator-contract.md` 的完整职责边界和 `references/workloads-and-slo.md` 的固定形态。提取 `assets/prompts.md` 作为 Agent 操作约束，取消“agent 可以逐档决定负载和停止”的任何临时理解。

交付本技能前，运行全量离线回归和 `scripts/self_check.py`；不把夹具/伪 SSE 的结果写成模型吞吐。

## 固定分工

- 让 Agent 只准备配置、核验身份与授权、启动唯一总入口、只读巡检和收集证据。
- 让脚本状态机唯一负责每个窗口、升档、冷却、平台停止、SLO 后续档停止、失败保留、幂等恢复和报告。
- 只有用户明确请求停止时执行 `stop`；请求回执不等于已经停止。等待属主的 `user_stopped` 和 `stop_receipt.json`，并检查 worker/采样线程已清理。
- 只有原失败档诊断完成且用户批准时，申请一个精确并发的隔离复验窗口。不得同档自动二次重试，禁止Agent逐档遥控。
- 只在脚本正常完成/计划停止/用户停止，或存在真实执行、证据异常时介入。正常运行时长、一次错误、普通网络失败分类、SLO变化或升档本身不构成停止理由。

## 模型切换工作流

1. 复制相应形态的配置，写入精确 `model_id`、`model_key`、新的 `scenario_id` 和新的 `run_id`。不得覆盖旧批次或复用旧 state。模型 ID 区分大小写。
2. 选定 `DATASET` 或 `AGENT`。沿用其固定负载、SLO与资格样本门槛，不能跨形态借用标准。
3. 校验并发总数、单 key 并发×key 数、精确档位可达性、结果根和模型/场景身份。目录必须是 `<root>/<scenario_id>/<run_id>`。
4. 生产前明确目标 URL、负载机 hostname、环境变量中的密钥、部署与校准协议。密钥不得进入配置、计划、SQLite、日志或报告。
5. 执行 `validate`，输出“没有请求”，验证通过后准备不可变 `plan.json`。详情见 `references/production-checklist.md`。

```bash
python capacity.py validate --config <config.json> --output-root <root>/<scenario_id>/<run_id>
python capacity.py prepare --config <config.json> --output-root <root>/<scenario_id>/<run_id>
```

## 唯一总入口和只读查看

生产只能从明确授权的独立负载机启动。以部署文档中的 systemd/transient service 运行，不依赖 Agent 会话或轮询推进。

```bash
python capacity.py run --plan <root>/<scenario_id>/<run_id>/plan.json
python capacity.py status --plan <root>/<scenario_id>/<run_id>/plan.json
python capacity.py report --plan <root>/<scenario_id>/<run_id>/plan.json
```

`run` 是正常请求的唯一来源。每次同一计划重入必须受 OS 锁保护；完成后的重入返回零新请求的幂等终态。status 含 PID 身份而不是存活证明，不可把静态 `running`、PID 文件或 heartbeat 文件存在解释为进程活跃。

## 停止、失败与单次复验

只有用户明确停止时：

```bash
python capacity.py stop --plan <...>/plan.json
```

停止阻止下一任务及下一轮模型调用。在途 HTTP 请求仍受请求超时和读取合同约束；不得谎称可中断远程已在计算的服务端请求。部分 SQLite 必须保留为 `complete=false`，不得纳入完整档 Goodput。

授权一个精确档的复验：

```bash
python capacity.py authorize-reverify --plan <parent>/plan.json --concurrency 128 \
  --reviewer <reviewer> --reason <completed-diagnosis>
python capacity.py run --plan <parent>/reverify/c128/<scenario_id>/<run_id>/plan.json
python capacity.py run --plan <parent>/plan.json
```

申请前读取 `references/recovery-and-evidence.md`。原子消费、父计划重新验收和密码摘要由脚本完成；禁止手工编辑 `consumed`、state、授权或库文件。原失败库保留，复测库独立 attempt 1。复验失败、SQLite/SHA 漂移或污染消费回执均需保留现场，不能再次自动发车。

## 固定报告和真实性边界

读取 `references/report-contract.md`，通过同一 `report.json` 数据生成 Markdown、CSV、HTML。固定19项顺序不得随会话改变；另列原始 Token TPM、请求级 SLO Goodput Token TPM、完整自然任务 Goodput。注明资格缺口、自然终任务分母、协议/文本摘要身份和未证明事项。

将 `OFFLINE_SIMULATION_NOT_MEASURED` 保留在整个示例包中。到达 c544 仅是计划边界；原始吞吐平台不代表长期安全容量；SLO 越界也不等于原始吞吐下降。真实工具 SLA、独占资源容量和 SOAK 均属另行证明。

若用户指定《DGX B300 大模型推理性能压测与产能极限判定》`v1.1-RC`，读取框架 `docs/rc-script-review.md` 的审查矩阵。该文档是待确认候选：2K/1K、动态阶梯、3000+1000/Wilson、DATASET 输出长度 Goodput 资格、新平台与 SLO 墙、五类上界不得静默写入当前计划。先在独立版本合同中取得明确确认；不得在运行中替换负载、SLO 或判停算法。现技能始终是既有 8K/1K 与固定十四档通用版入口，不是 RC 已实现声明。