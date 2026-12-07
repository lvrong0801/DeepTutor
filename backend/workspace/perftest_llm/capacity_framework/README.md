# LLM 固定形态产能测试框架

一个**模型 config 驱动、单队列自治、SQLite 原证据、固定报告**的可复用离线包。目标是在换模型时复用执行流程，而不是依赖 Agent 逐档发脚本或临时解释 SLO。

> 本目录当前只完成了 Windows 下的离线开发回归和伪 SSE 协议测试。**没有发起生产请求、没有恢复历史压测队列、没有取得任何模型的产能极限。** `examples/` 中的档位和数值均是合成证据夹具。Linux 运行、真实 load-generator 的并发、运行中网络、真实网关、usage 校准和长稳仍需独立验收。

## DeepTutor 平台扩展（2026-11-30）

同一状态机现支持审核后的 `explicit_tiers` 非等差档位及 DATASET 自定义输入/输出 token；保留原有固定档位与 8K/1K 配置的兼容性。平台场景的 DATASET/AGENT 分别生成自己的计划和证据，按顺序执行。扩展不删除复验、错误保留、停止回执或原 SQLite 校验，也不把不同负载形态混合为已证明产能。

## 目录

- `capacity.py` / `capacity_kit/`：唯一命令入口、不可变计划、执行器、状态机、证据和报告。
- `configs/model-capacity.example.json`：短窗合成示例，标注 `OFFLINE_SIMULATION_NOT_MEASURED`。
- `configs/model-capacity.production.template.json`：供审查的生产模板，不是已执行的计划。
- `tests/`：零网络证据、消息链、并发、锁、停止、复验、SSE 和报告回归。
- `bin/run_detached.sh`：具备环境前置拒绝的 Linux systemd 单独入口，尚未在本轮远程实机验收。
- `skills/llm-capacity-testing/`：标准 Skill、约束提示词、负载/SLO/恢复/报告/生产前文档与自检。
- `examples/final-verified-v1/`：已复核的 DATASET 与 AGENT 各十四档、各 14 个原 SQLite 的非实测示例；JSON/Markdown/CSV/HTML 同版。
- `dist/llm-capacity-testing-rc-review-20261130T034532Z.zip`：本轮 Skill 的 8 文件逐字节一致且通过完整性校验的包；旧 `dist/llm-capacity-testing.zip` 保留作为历史版本。
- `docs/validation.md`：实际验证结果与未验收边界。
- `docs/rc-script-review.md`：逐项对照 `v1.1-RC` 的“条款→实现→证据→判定”矩阵；文档是候选修订，未自动切换既有计划。

`examples/` 下其他早期未完成目录是开发证据，不是交付示例；不要读取为完成结果，也不自动清理。

依赖：Python 3.10+ 标准库，无需 pip 安装。测试仅使用本地假客户端、mocked urlopen 与合成 SQLite 证据，不需要网络、模型密钥或生产网关。

## 复用入口

```bash
python capacity.py validate --config <config.json> --output-root <root>/<scenario_id>/<new_run_id>
python capacity.py prepare --config <config.json> --output-root <root>/<scenario_id>/<new_run_id>
python capacity.py run --plan <root>/<scenario_id>/<new_run_id>/plan.json
python capacity.py status --plan <root>/<scenario_id>/<new_run_id>/plan.json
python capacity.py report --plan <root>/<scenario_id>/<new_run_id>/plan.json
```

`validate` 不发请求；`prepare` 写不可变 plan；`run` 是模型请求唯一入口。队列自己完成采样、窗口控制、升档、平台或 SLO 后续档停止、冷却、失败保留和报告。计划完成再次 `run` 不会发新请求。

只有明确用户停止才执行：

```bash
python capacity.py stop --plan <...>/plan.json
```

`stop` 返回“已请求”而非“进程已停止”。 owner 停止所有新任务/新轮次、关闭采样和 worker，将部分原库标记为不完整并写 `stop_receipt.json` 后才算清理完成。未取得回执前查看状态，不创建新队列替代它。

## 两种固定负载和停止政策

- DATASET：8K/1K 目标 token、单请求；精确输入/输出必须由目标模型 usage 校准。固定推荐 SLO 为 TTFT p99≤2000ms、TPOT p99≤80ms、请求级 Goodput 采用 TTFT/TPOT 合格系数；E2E p95≤10000ms 属于完整任务判据、任务成功率≥99%、技术错误率参考1%。
- AGENT：五轮真实模型调用，每轮输出目标1024，生产 think-time 0.5–2s，合成工具但不执行工具。SLO 为 TTFT p99≤1500ms、TPOT p99≤30ms、请求级 Goodput 采用 TTFT/TPOT 合格系数；完整任务 E2E p95≤60000ms、完整任务成功率≥95%、技术错误率参考1%。

两种 SLO 是测试目标而非签署 SLA。AGENT 至少100个有效窗自然终任务，DATASET 至少 max(20,2×并发)有效窗原请求。样本不合格的档保持证据待检，不能借另一形态阈值或下一步补样本通过。

`observe_and_continue` 将 SLO 越界只当观察；`stop_after_next_slo_breach` 在首个证据合格的 SLO 越界档后，执行下一连续完整档再停止。三个连续原始 Token TPM 档相对极差≤5%可停止平台。到 c544 只是边界，不是自动认证产能极限。

## 单次失败档复验

原失败 SQLite、日志、request/task 分母不得删除或改写。用户明确批准后，为精确原失败并发申请**只一次**的 attempt 1 隔离替换窗：

```bash
python capacity.py authorize-reverify --plan <parent>/plan.json --concurrency 128 \
  --reviewer <reviewer> --reason <diagnosis-completed>
python capacity.py run --plan <parent>/reverify/c128/<scenario>/<run_id>/plan.json
python capacity.py run --plan <parent>/plan.json
```

脚本负责签发、消费与父接纳；agent不得手工修改 `consumed` 或 state。子档合格由原证据重验后父状态机才恢复。复验失败、污染授权、原库 SHA/字节改变和重复签发都被拒绝。`execution_failed` 与明确 `hold_diagnose` 的异常保持可以使用这个已保留档位的入口；资格不足型 `hold_evidence` 不能借它补样本，签发授权但尚未建库的故障不得凭空构造恢复点。

失败旁证以请求 SHA、task/turn、模型、scene/run、计划 SHA 和文件 SHA/字节数核对。缓存 `NULL` 保持 unknown，不补零；命中率只以有观测的成功请求输入 token 为分母。AGENT 同时报告含 think-time 的任务 E2E 与不含 think-time 的模型累计耗时；当前 SLO 固定采用前者。消息链是摘要和历史绑定校验，不含全文，也不宣称可独立重建全部请求字节。

## 固定报告

`report.json`、`report.md`、`report.html`、`panel_19.csv` 来自同一已验收的 state；每档原 SQLite 完整性/SHA/字节数及从原请求重算的指标也须一致。19项生产面板顺序见 Skill 的 `report-contract.md`。另有原始 TPM、请求级 SLO Goodput TPM、完整自然任务 Goodput、SLO/资格摘要、失败分母、证据身份和未证明事项。

AGENT 使用合成工具上下文而非实际业务工具。SSE 原字节摘要和响应文本摘要分别保留；ITL 没有可靠采样时为空；TPOT 是流时长/服务端补全 token 用法。

## 自检与验收

```bash
python -m unittest discover -s tests -v
python skills/llm-capacity-testing/scripts/self_check.py
python bin/rehearse_examples.py --base <new-empty-rehearsal-root>
```

`rehearse_examples.py` 用与生产相同的证据阅读器、状态机和报告器生成独立新夹具包，不发模型请求。当前未宣称完成的内容、Linux/生产部署待办与本地验证结果记录在 `docs/validation.md`。不得以离线合成 c544 样例推断 Kimi-K3.1-Pro 的实际容量。