# 离线框架验证记录

验证日期：2026-11-30。环境：Windows、Python 3.13.12；仅本机标准库、合成 SQLite、假客户端和 mocked SSE。

## 本次交付结论

桌面框架的离线代码、双形态报告、标准 Skill 和示例包已完成本轮验证。**没有连接压测机或生产网关，没有恢复历史压测队列，没有真实模型请求，没有 Kimi-K3.1-Pro 或其他模型的实测产能结论。**

`OFFLINE_SIMULATION_NOT_MEASURED` 是全部示例的固定证据模式。c128→c544 是配置的十四档计划边界，不是任何模型的实测容量极限。

## 当前 RC 审查版最终回归

冻结代码与测试后，使用标准库 discovery（`test_*.py`）完整执行四个模块：**54/54 通过，135.112 秒，退出码 0**。

| 模块 | 通过 | 本轮覆盖重点 |
|---|---:|---|
| `test_adapters.py` | 7/7 | fake SSE、身份/usage、缓存 unknown、socket 超时与错误分类 |
| `test_framework.py` | 26/26 | 双形态、三轨、四视图、缓存、诊断旁证正负边界及原证据防篡改 |
| `test_lifecycle.py` | 15/15 | 真线程假客户端、窗口/停止、异常保持及失败时间兜底 |
| `test_recovery_negative.py` | 6/6 | 完整异常父子复验、原库不变、原库污染/伪造回执/重复授权拒绝 |

统一命令使用正确的工作区 `PYTHONPATH`，所有 54 项均为零网络离线测试。此前 52/54 与 54 项中一项失败的运行均被完整保留为中间过程：前一项来自伪造旁证的准入缺口；后续失败包括把合法身份误放进了伪造负例，以及反向验证试图重开原 SQLite，后者被 `FileExistsError` 正确阻止。最终将拒绝异批次旁证与接纳合法同身份旁证放入两个独立合成库，不重开或覆盖被拒绝的原库。不再用修复前 44 项或旧 40 项代替本次验收。

新增覆盖包括：

- `EvidenceHoldRequired → evidence_held/hold_diagnose → 一次子档 → 父接纳 → 原库字节不变` 的零网络完整链；末尾替换纯决策函数为计划边界，不篡改负载或执行十四档扫描。
- 显式 `wall_start=None/wall_end=None` 诊断异常使用本次请求的有限墙钟兜底，不能进入非空 SQLite 时间列。
- 缓存缺失/矛盾、终流矛盾、失败旁证 schema/计划/scene/run/task/turn/request SHA/错误分类/模型及文件 SHA/字节数；报告缓存观测率及双耗时；同一报告四视图一致性。
- 被拒绝的伪造旁证库不被重开；合法同身份、同摘要、同字节的失败旁证在另一个独立合成库验证可准入。
- 拒绝重复签发同档授权，即使在父复验已完成后也报告唯一授权已用，而不是泛化状态限制。

当前框架审核报告见 `rc-script-review.md`。RC 文档没有自动激活：DATASET 2K/1K、动态阶梯、3000+1000/Wilson 决策档、Goodput 平台公式和同一指标连续档 SLO 墙均未静默替换本版合同。最新消息快照只加过不完整请求参数字段，已经撤回；全文重建仍未实现。

## 旧交付版历史结果

2026-11-30 较早代码曾取得 `python -m unittest discover -s tests -v` 单次 **40/40 通过，108.770 秒**。那批测试统计为 framework 20 / adapters 5 / lifecycle 12 / recovery negative 3，随后适配器与本轮负例继续增改。这里保留其历史事实，不将其描述为当前修订版本的复验结果。

较早阶段曾出现 Goodput 测试将 AGENT 单轮请求当完整任务计数的算术错误，以及时钟 mock 和资格夹具构造偏差；均不改变生产阈值。新结果必须以当前统一退出码列出后才能称本轮通过。

## 关键晚期修复

- 请求级 SLO Goodput 使用 TTFT + TPOT 合格请求的 token；完整任务 E2E 只用于完整自然任务轨，不另造请求 E2E 阈值。
- 增加对全部请求超过 TTFT 或 TPOT 限制的子夹具，验证请求级 Goodput 为零；完整任务轨仍检查轮数、自然终点及任务 E2E。
- 生产配置 AGENT 的 0.5–2 秒 think-time 通过本地假客户端与受控时钟验证五轮调用、四段等待和轮间停止，不发网络请求。
- `evidence_held` 不再在异常收尾被覆盖成 `execution_failed`；样本不足保持原状态，不自动重试。若用户明确停止，同一属主可以封存它，不发下一档。
- AGENT 历史 assistant 与合成 tool 的校验持续要求真实 response ID、响应文本 SHA 和精确工具位置。
- SQLite 在 worker/采样结束后 checkpoint 并切换 `journal_mode=DELETE`；连接显式关闭，避免 Windows sidecar/文件占用。
- JSON 原子写入写齐、flush、fsync 后以同路径 `os.replace` 替换，保留失败 `.pending` 供诊断；不再反复删除 `.pending`，修复中途打断示例的原子写瓶颈。

## Skill 与配置自检

- 本轮 `scripts/self_check.py`：结构化文档、模板清理、DATASET validate、AGENT validate 全通过，`network_model_requests=0`。这是一次现行源文件自检，不替代刚才的 54 项全量回归。
- 用户级 `performance-test-autonomy/scripts/inspect_evidence.py --self-test`：3/3 通过，0.155 秒，只读核验逻辑无网络。
- 示例模型配置的 `capacity.py validate` 显示 14 档和 `no_requests_issued=true`。
- 当前框架所有 Python 文件完成 AST 语法解析，这是补充静态检查，不替代测试。
- 当前 Skill 包 `dist/llm-capacity-testing-rc-review-20261130T034532Z.zip`：ZIP 完整性通过，8/8 条目均为 Posix 相对路径且与源文件逐字节一致。SHA-256：`67c9afb6a3c199dd582e0580bcc27d63c79a6b44827f967e042968b91f10c2f1`。
- 旧 `dist/llm-capacity-testing.zip` 保留，不能当作本轮修改后的源文件包。中间生成的 `dist/llm-capacity-testing.rc-review.zip` 使用 Windows 反斜杠条目名，未通过标准 ZIP 名称回读，也不是交付版本；使用带时间戳的位置条目版替代。没有删除这些开发产物来掩盖验证过程。
- `bin/run_detached.sh` 无计划时返回拒绝码及用法；**未运行 Linux systemd**，没有用这个离线拒绝测试冒充部署验收。

## 非实测示例复核

交付入口：`examples/final-verified-v1/manifest.json`。

- DATASET：14 个 observation、14 个原 SQLite、`completed_boundary`、`OFFLINE_SIMULATION_NOT_MEASURED`。
- AGENT：14 个 observation、14 个原 SQLite、`completed_boundary`、`OFFLINE_SIMULATION_NOT_MEASURED`。
- 两种形态共 28 个原库逐一通过身份、字节数、SHA、完整性及从原始 request/task 重算 state 的复核。
- JSON/Markdown/CSV/HTML 四文件存在，19 字段保留；无可靠 ITL 时 JSON 为 `null`、CSV 为空、Markdown 为 `-`。**历史示例没有被本轮模板更新重新生成，不能把现有回归说成这些静态文件包含本轮新增字段。**当前新增缓存/双耗时/限制说明由临时独立运行中的 `test_report_displays_cache_provenance_and_both_agent_time_definitions` 与四视图测试验证。
- 这些数值只展示状态机和格式，不能用于任何模型容量比较。manifest 中机器相关的旧临时绝对路径目前本机可访问，是可移植性缺口，不是失证；迁移入口须另版生成相对索引与 SHA 清单，不改写历史 plan/state。

`examples/` 下存在先前被环境安全删除策略拦截的未完成开发目录，均不作为交付示例。没有为生成示例而清除原 SQLite、失败证据或旧 state。

## 明确未验收、不可宣称完成的事项

1. **Linux 与部署**：跨进程 OS 锁双开、systemd 脱会话、会话断开恢复、Linux 高并发 worker/采样、文件句柄和实际进程身份。
2. **真实负载与网关**：真实 HTTP/SSE 网络尾部、超时、长输出、真实 load-generator 并发放量、模型名/网关/key 的实测配置。
3. **校准采集**：代码只具备校准门禁，不提供发真实校准请求的 CLI。真实 8192/1024 usage、每个目标的输入校准和五轮真实历史链须在独立授权环境执行并保留服务响应证据。
4. **认证定义**：未证明独占资源长期安全容量、真实工具 SLA、生产签署 SLA、SOAK 或任何模型极限。
5. **生产恢复**：本轮一次复验均为离线合成验证，不能替代失败生产档的真实原库接纳、部署替换与孤立复验。

生产执行必须另行明确本轮模型、DATASET/AGENT 形态、目标 URL、负载机 hostname、环境密钥、守卫、校准和开始口令。Skill/框架的存在及本文件均不构成生产请求授权。

## 快速复核命令

从本目录执行（会先进入包含脚本的目录）：

```bash
python -m unittest discover -s tests -p test_framework.py -v
python -m unittest discover -s tests -p test_adapters.py -v
python -m unittest discover -s tests -p test_lifecycle.py -v
python -m unittest discover -s tests -p test_recovery_negative.py -v
python skills/llm-capacity-testing/scripts/self_check.py
```

新示例必须指定全新的空根目录；不覆盖成功示例或失败证据：

```bash
python bin/rehearse_examples.py --base <new-empty-rehearsal-root>
```
