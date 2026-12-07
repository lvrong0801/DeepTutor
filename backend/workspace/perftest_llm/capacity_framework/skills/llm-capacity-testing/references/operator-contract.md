# Agent 与测量脚本的职责合同

## 目标

提供一个 config 换一个精确模型 ID 即可复用的测量框架；负载发起、自然任务、窗口、升档、停止、失败保留和报告由脚本一次性执行，Agent 会话退出不能影响测量队列。

## Agent 可以做什么

- 读取已授权配置，区分模型展示名与精确网关 ID，保留大小写。
- 区分当前轮任务，创建全新的 scene/run 可写根，不产生跨批次覆盖或旧 state 重绑。
- 审查 guards、SLO、样本门槛、工作窗口、部署 SHA、hostname、密钥环境变量及 usage 校准。
- 发起唯一入口、只读查看进程身份/心跳/状态/SQLite/报告，收集原证据。
- 遇到真实执行器失败或证据不一致先存档并离线诊断；有明确批准才为一个失败档发出一次复验。
- 用户明确停止时调用 stop，并以 owner 回执核实清理，不以一次请求状态谎称已退出。

## Agent 不得做什么

- 不得临时改负载、SLO、样本门槛、升档、停止规则、复验配额或原始证据。
- 不得按运行时长、窗口推进、一次失败、普通网络错误/429、SLO 观察或自己的解读停止或重跑。
- 不得把监控轮询变成逐档发车命令，也不得因监控结束让正常状态机失去下一档。
- 不得手工修改消费回执、授权布尔、state observation、SQLite 或凭据。
- 不得在生产授权缺失时报“开始压测”，不得在本机直连生产网关探活或测量。

## 唯一正常总入口

`python capacity.py run --plan <immutable-plan.json>`

一个计划属主持 OS 锁串行推进所有档。重复进入终结态只返回 `idempotent_terminal`、`new_model_requests=0`。`execution_failed`、`evidence_held` 和没有有效替换窗的 `reverify_authorized` 都必须停止自动推进。

## 停止状态语义

`request_stop.json` 是显式请求，不是退出证明。worker 在每个新任务和新模型轮之前检查，思考等待也按可重入检查退出。已发到 HTTP 的请求不能被假象为无副作用中断，仍适用读超时。

只读采样线程先停止，worker 退出后关闭部分 SQLite（`window_terminal.complete=false`）。队列写 `user_stopped`、清 PID、写 stop_receipt，然后才返回。部分库拒绝进入 aggregate，不能用已读行凑满一个“完整档”。

`terminal_grace_s` 仅约束已启动请求的任务尾部等待，不额外派发请求、不凭运行时长终止真实负载。