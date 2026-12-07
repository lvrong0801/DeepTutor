# 按 v1.1-RC 文档审查桌面产能框架

审查日期：2026-11-30。来源：桌面《DGX B300 大模型推理性能压测与产能极限判定.docx》的只读正文导出。

## 审查结论

**不能认定当前脚本已经完整实现该文档的产能认证合同。**现有脚本的队列自治、双形态隔离、逐请求/任务证据、部分窗口拒绝、失败保留及一次复验是有实际代码与离线测试支撑的；本轮修复了若干确定的实现缺陷。但 RC 首页明确写明“规则修订候选，待用户确认”，不得把其中负载、阶梯、样本、停止和认证规则静默写入正在使用的计划。

本轮只修改桌面开发框架及离线测试；不连接压测机、生产网关，不恢复历史队列，不请求模型，不改变生产执行授权。原 Word 没有保存编辑。`docs/.rc-source-review.html` 是审查辅助导出，不是新的实测证据。历史示例仍为 `OFFLINE_SIMULATION_NOT_MEASURED`。

最终代码状态下的零网络完整回归为 **54/54 通过，135.112 秒，退出码 0**：adapters 7、framework 26、lifecycle 15、recovery negative 6。失败旁证在两个独立合成库分别验证“异批次拒绝”和“合法身份准入”，没有重开被拒绝的原库。实际记录见 `docs/validation.md`。

判定词：**已修复**是本轮确认的实现缺陷；**相符**是现有实现与文档该项一致；**待确认合同**是 RC 与现有冻结合同不同，需要用户明确选择；**实现缺口**是目标已经明确、当前却没有实现；**文档歧义**是 RC 内部或跨版本仍需统一；**未实测**是不能由本地伪造套接字或合成 SQLite 证明的事项。

## T0：当前基线不是 RC

| 项目 | 当前实际锁定的合同 | RC 候选要求 | 判定 |
|---|---|---|---|
| 计划版本 | `llm-capacity-framework/v1`，没有 RC 版本字段或 RC 已批准标识 | `v1.1-RC`，待用户确认 | **待确认合同**，不得静默套版 |
| DATASET 固定负载 | `contracts.py:99-126`：8192 输入、1024 输出、单请求；计划校验强制相等 | 本轮 WATER_DS 2K 输入 / 1K 输出 | **待确认合同** |
| AGENT | `contracts.py:125-131`：五轮模型调用，每轮 1024，合成工具上下文；生产 think-time 0.5–2 秒 | 五轮合成上下文，与真实工具执行/真实产品分开 | **相符**：没有伪装为真实工具或产品 SLA |
| 生产窗参数 | `contracts.py:140-158` 可配置 discard/measure/cooldown/grace，值来自不可变计划 | 弃载 180 秒、有效窗 1800 秒，另行 SOAK | **待确认合同+实现缺口**；不能把短窗称为 SOAK |
| 本地复现 | 合成模式限制短窗，统一使用零网络测试 | 最终产能需生产测量与独立证据 | **相符的离线边界**，不构成产能验收 |

## 一、已确认并修复的实现问题

| 编号 | 脚本位置 | 问题与修复 | 离线验证 |
|---|---|---|---|
| B1 | `recovery.py:17-32`、`queue.py:335-341` | 执行器已有合法 `evidence_held/hold_diagnose`，授权却只接受 execution_failed 状态，合法异常档无法进入一次复验。现仅开放明确的诊断保持，资格不足保持仍拒绝异常复验。 | `test_diagnostic_hold_can_authorize_only_its_exact_failed_tier`、`test_qualification_only_hold_cannot_receive_an_exception_reverify`；完整链见 B2。 |
| B2 | `recovery.py:25-29` | 重复签发检查原先位于状态和档位检查之后，父档已接纳后轮到的只是泛化“不允许复验”。现优先拒绝同档第二次授权。 | `test_real_diagnostic_hold_completes_one_exact_parent_child_reverify`：原档→保持→授权→子档→父接纳→重复拒绝；原 SQLite 字节保持。测试结尾只替换纯决策函数为计划边界，不改负载、档位或 SLO。 |
| B3 | `runners.py:399-405` | 成功路径曾无条件用 `wall_start + duration` 重写适配器 `wall_end`；显式 `wall_end=None` 也不会被 `setdefault` 修复。现只对非数值或 bool 的使用本地请求级墙钟兜底。 | `test_valid_local_client_time_is_not_replaced_by_a_fabricated_zero_timestamp` 与真实假客户端时间测试。 |
| B4 | `runners.py:409-452` | 失败异常的 `wall_start=None/wall_end=None` 经 `.get()` 可能进入 SQLite 非空时间列；早期失败墙钟还可能误用整档起点。现使用本次请求起点及单调钟差值，保留合法适配器时间，失败空文本使用空串 SHA。 | `test_explicit_none_failure_times_have_finite_request_local_fallbacks`、AGENT 第二轮模拟 503 和 HTTP mock 测试；断点旁证保留，秘密/messages 脱敏。 |
| B5 | `evidence.py:202-246` | 原失败旁证准入只比较 task/turn/request SHA/错误类型/模型，缺少旁证 schema、计划 SHA、scene/run 身份。现补齐七项绑定，同时仍核对旁证实际文件 SHA 和字节数。 | `test_report_requires_original_diagnostics_before_admission` 伪造异批次旁证拒绝、同身份同摘要合法旁证准入；`test_cache_unknown_and_contradictory_success_facts_are_rejected` 拒绝伪造摘要。 |
| B6 | `tests/test_framework.py:256-281, 462-500` | 本轮编辑中的语法重复与未定义 `expected` 是测试缺陷，不是产品行为。已补齐三子例的 SQLite commit、封窗和各自预期错误，不放宽产品断言。 | 最终实际运行结果见 `docs/validation.md`；不以历史 40 项或修复前 44 项代替本次结果。 |

## 二、文档条款 → 实现 → 证据 → 判定矩阵

| 文档主题 | 脚本位置与当前实现 | 离线证据及缺口 | 判定 |
|---|---|---|---|
| 决策主体、禁止 Agent 逐档遥控 | `run_queue()` 是唯一正常入口；`evaluate()` 决策并持久 state；单档、任务和窗口由 `run_tier()/run_task()` 执行。 | 双形态十四档边界、幂等重入、真线程假客户端测试。没有真实 Linux 长队列验收。 | **相符于本版合同**；生产部署未验收 |
| 并发阶梯 | `contracts.py:88-95` 只允许 32 的倍数且预写 `scan.tiers`；示例 c128→c544 共 14 档；`evaluate()` 顺序升档。 | `test_no_silent_guard_clamp_and_step`、完整边界测试。RC 是 8/16/32/64/128，128 后 +32，下一档按已闭合证据生成，不能预写死。 | **待确认合同**，现有算法不是 RC 动态阶梯 |
| DATASET 决策样本 | `evidence.py:315-320` 实际为 `max(20,2×当前并发)` 有效窗请求，实时聚合使用当前档并发。 | `test_qualification_gaps_hold_queue_and_permit_an_explicit_final_stop`。RC 至少 3000 个技术成功且流完整请求，另至少 1000 个相同请求具备完整时延/token 证据。 | **待确认合同**；当前不是 3000+1000 |
| AGENT 样本与 Wilson | `evidence.py` 检查至少 100 自然终任务；`contracts.py:350-376` 计算观测任务成功率/SLO。没有 Wilson 双侧 95% 下限。 | 一轮 100 任务合成完整证据与不足保持测试。RC 使用下限大于 90% 仅作抽样精度，不替代成功率点估计。 | **实现缺口** |
| Goodput 三层资格 | `evidence.py:269-312,335-383` 分别提供原始 Token TPM、请求级 TTFT/TPOT Goodput、完整自然任务 Goodput/min；请求 E2E 不被错套为单请求 SLO。 | `test_goodput_separates_request_limits_from_full_task_e2e`。RC §2.2.1 明确逐请求资格与档级 p99/p95 是两层判据。 | **这一层面相符**，没有把 p99 错当单条请求百分位 |
| DATASET 输出长度 | `evidence.py:353-356` 只报告输出长度偏差 p95；请求资格仅技术成功/终流/TTFT/TPOT。 | `test_goodput...` 覆盖时延过滤，没有按 RC 输出长度约束过滤的测试。RC Goodput 明确包含“输出长度约束”。 | **待确认合同+可见实现差异**，偏差阈值及合格域需先锁定 |
| SLO 越界档与 Goodput | 当前请求/任务按各自资格计算；`assess_metrics()` 另行计算档级 SLO。报告保留越过 SLO 的请求级观测。`named_results` 不认证 C_best_tput。 | 现测试证明分离算法，但未实现 RC “越界档不作为 SLO 合格档/不参与 safe 或 C_best_tput”完整认证域。 | **待确认合同**；不得把现三轨直接称为 RC 认证曲线 |
| 平台公式 | `contracts.py:379-421` 三个连续 `slo_evaluable` 档，比较 `raw_total_tpm` 相对极差是否不超过 5%。 | `test_no_slo_stop_in_observe_mode` 等。RC 使用三个相邻决策有效档的 Goodput 两段增长率小于 5%，且 L(Cn)>1.5×L(C(n-2))；还要求 C(n-2) 是此前 SLO 合格档 Goodput 峰值。 | **待确认合同**，不能用原始 TPM 极差冒充 RC 平台 |
| SLO 墙与停止 | `contracts.py:402-424` `stop_after_next_slo_breach` 在首个越界档后的一个连续档完成后停止；另有 observe 模式。 | `test_slo_followup_needs_a_second_full_new_tier`、`test_no_slo_stop_in_observe_mode`。RC 是同一受控指标在两个连续决策有效档越界，不拼凑不同指标凑两档。 | **待确认合同** |
| 技术错误与异常保持 | 生产任一已分类模型失败触发 `EvidenceHoldRequired`，禁止下一轮/下一档，留部分库；完整档聚合计数技术失败和终流失败；连续两个完整档错误率大于 1% 会 hold。 | AGENT 第二轮故障无第三轮、原行与脱敏旁证保持；`evaluate` 连续两档测试。**RC 一处写“单档错误率>5%或连续两档>1%立即停止升档”，另一处“任一模型调用成功率<99%后停止新增负载”。** | **现行更保守+文档歧义**；阈值和“资格失败/停车/保持”须用户统一，不自行选择 |
| 技术成功、终流与自然任务 | `runners.py:96-137,467-482` 分离 technical_success、terminal_observed、success；`evidence.py` 复算任务轮数、自然终窗与三轨。 | 终流矛盾、请求错误、窗口部分记录均拒绝纳入完整观察；失败请求不从分母删除。 | **相符于本版合同** |
| 失败保留与一次复验 | `queue.py:286-341` 部分 SQLite `complete=false`；`recovery.py` 签发、消费、接纳及原文件 SHA。 | 完整异常父子复验、失败/停止子档不接纳、污染原库拒绝、伪造消费回执拒绝；不能给“授权后尚未建库”的故障凭空造复验点。 | **已修复并验证的局部合同**；实机恢复仍未验收 |
| 缓存观测 | `adapters.py` 读 usage 缓存字段；`evidence.py:211-216,327-367` 区分 observed/unknown，NULL 与 0 不互换；命中率只用已观测输入 token 作分母。 | 全 unknown 命中为空、覆盖率为 0、unknown+0 拒绝；报告说明这是 usage 观测而非独立 KV 命中认证。 | **相符于观测层**；cold/warm verified、热态目标、缓存驱逐与命中/未命中 TTFT **未实现** |
| AGENT 双耗时 | `runners.py:524-548` 保存任务 E2E（含 think-time）与 model_time（不含），聚合 p95；当前 SLO 仍用前者。 | `test_report_displays_cache_provenance_and_both_agent_time_definitions` 和受控 think-time 测试。RC 表格有“不含 think time”表述，同时强调完整任务 E2E。 | **实现已区分；SLO 选择为文档歧义/待确认**，运行中不得换口径 |
| 消息链及原证据强度 | `runners.py:367-391,463-548` 保存逐轮角色、工具 ID、响应 ID、内容 SHA、请求/响应摘要；`evidence.py:141-178,274-279` 重算链聚合 SHA、历史绑定及角色/工具位置。 | 五轮快照、重复助手、错误工具位置、历史文本/响应身份负例。**没有全文，未从快照独立重建请求体重算 request_sha256，也没有完整消息内容重放认证。**先前仅加请求参数字段的试验已撤回。 | **现有摘要校验有效，内容级证明仍是实现缺口**；不得称“完整证据链已闭合” |
| 原始库、报告与防篡改 | `contracts.load_state` 重读原库指标；`report.py` 从已核验 state 生成 JSON/Markdown/CSV/HTML；固定 19 字段和 REPORT_SCHEMA。 | 指标篡改、state/plan 身份、四视图和 panel 字段回归；本轮新增缓存观测率、模型累计 p95 和限制说明。 | **本版范围内相符**；完整首 Token/尾部网络时延仍未实测 |
| 实时流超时 | `runners.py:38-45` 依赖 `response.fp.raw._sock.settimeout`；request timeout 是 socket 读超时，不是总生命周期 deadline。 | fake SSE/mock socket 覆盖分类、读取超时与显式停止；`stop_check` 不能解除阻塞 read。 | **真实 HTTPS、标准库版本和高并发兼容性未实测** |
| 五类上界 | `report.py:58-65` `C_max_safe/C_best_tput/C_knee` 均不给出已证明数值，明确非独占资源和长期 SOAK 未证明。没有同步资源原始证据、资源余量公式、网关归因或 SOAK 状态机。 | 离线测试验证报告不误认证；不是资源/网关/SOAK 实测。 | **边界声明相符；五项判定算法及生产证据未实现**。1800 秒扫描档不等于 SOAK |
| 模型、拓扑、校准 | 计划大小写敏感，凭据环境变量不入 SHA；生产首档要求独立校准文件与响应身份。hostname 是前置身份闸门。 | 本地只有合成 gate-only 校准。真实 tokenizer/usage、模型版本/精度、节点/GPU 拓扑、代理关闭和 RTT 没有实测。 | **生产证据缺口**，门禁存在不等于校准完成 |

## 三、历史示例与交付索引

DATASET 与 AGENT 示例各有 14 个 observation、14 个原 SQLite，共 28 库。本轮只读按 state 中的文件名、字节数及 SHA 复核全部一致；报告四视图存在，仍为离线非实测标签。没有覆盖或迁移这 28 个库。

`examples/final-verified-v1/manifest.json` 保留本机旧临时根目录的绝对路径。这些路径本机目前可访问，故不是“失证”；但索引不适合作为迁移后的唯一入口，应另版生成相对索引与 SHA 清单，而不是改写历史 plan/state。

## 四、必须另行确认的升级决策

1. 是保留当前 8K/1K、固定十四档通用复用合同，还是正式启用 RC 的 WATER_DS 2K/1K 与从 c8 起的阶梯；若两者都要，应命名独立 profile、计划 schema 和结果目录。
2. DATASET 逐请求输出长度约束的数值、容差、测量单位，以及“满足适用 SLO 的完整档”对 Goodput 认证域的影响。
3. 3000+1000 样本、Agent Wilson 下限和“决策有效档”在整个状态机中的精确定义。
4. RC 平台、SLO 墙、单档/连续档错误保持、受阻后的恢复及一次复验的优先级。RC 自身关于低于 99% 和超过 5% 的两种触发叙述需要明确裁决。
5. AGENT 任务 E2E 与不含 think-time 的模型累计耗时，哪一个进入档级 SLO，另一个作为何种观测。
6. 冷/热缓存认证目标、服务端资源原始证据、资源余量阈值、网关审计归因和独立 30 分钟/24 小时 SOAK 的准入条件，以及真实负载机执行合同。

这些选择必须通过新计划版本、对应零网络回归与生产前验收实现；不得直接改已有 state、SQLite 或运行中的计划。一次复验仍须用户针对具体原失败档另行批准。

## 五、本审查不排除的事项

本报告不是对“文档里所有公式都已实现”的声明，也没有做出 Kimi-K3.1-Pro、DATASET 或 AGENT 的实际产能结论。生产 HTTP/SSE、真实 tokenizer/usage、长时多线程/多进程负载、Linux/systemd、跨进程锁、原生产档复验、资源指标、真实工具、SOAK 及缓存冷热均未在本轮实测。确切测试数字以 `docs/validation.md` 的当前版本记录为准。
