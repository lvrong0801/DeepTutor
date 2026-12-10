# 生产前检查与脱会话运行

本页提供部署合同，不是本轮生产执行授权。本地 Windows 禁止直连生产 LLM 网关做压测、探活或冒烟；真实负载仅能从本轮明确授权的负载机发起。

## 发车前

1. 加载 `performance-test-autonomy`，识别当前项目生产网关与负载机的明确地址/IP。不要根据一个 URL 猜测环境。
2. 配置 `form`、精确 `model_id`、新的 `scenario_id/run_id`、并发守卫。示例从 c128 到 c544 并不为新模型证明这些档合理，上限按实际 key/网关权限配置。
3. 填 `target.base_url`、`target.credential_env`、`runtime.source.expected_hostname`。API key 仅由环境注入，禁止写到 plan、代码、日志或交付报告。
4. 复制代码与配置到授权负载机，记录文件 SHA、权限、部署根及核对结果；发布前先备份被替换版本，保留原测量。不要强杀正在执行的旧脚本以换代。
5. 在 Linux 运行同一全量离线回归及并发双开验证：跨进程 OS 锁、断线恢复、 SQLite WAL、线程尾部和用户停止。Windows 回归不能替代这条验收。
6. 在明确单独授权的实流量校准阶段采集每个目标模型的流式原响应、真实 request/response ID、服务端 usage 与终流。DATASET 目标需证明精确的8192/1024 token；不合准则调整输入并由计划重新固化，不得从字符数猜测。
7. 将不含密钥的校准证据放在当前 run 的 `calibration_evidence/`；按 `queue.calibration_gate` 的 schema 准备 `calibration.json`。每行绑定计划 SHA、模型 ID、真实 request/response SHA、服务端 input/output usage 和证据文件；DATASET 须逐行等于 8192/1024。当前只提供门禁，不提供发真实校准请求的 CLI，Agent 不得用自己的临时校准脚本代替独立授权、持久原响应和受审实践。预热/校准请求不属于任何实测窗口。

## 独立运行（Linux）

将框架复制至某个明确的部署根，例如 `/opt/llm-capacity-framework`。以该根为工作目录，不对整个用户目录分配权限。

```bash
cd /opt/llm-capacity-framework
python3 capacity.py validate --config <reviewed.json> --output-root <root>/<scenario_id>/<run_id>
python3 capacity.py prepare --config <reviewed.json> --output-root <root>/<scenario_id>/<run_id>
systemd-run --unit="llm-capacity-<scenario_id>-<run_id>" --same-dir \
  --setenv=MODEL_GATEWAY_API_KEY \
  /usr/bin/python3 /opt/llm-capacity-framework/capacity.py run \
  --plan <root>/<scenario_id>/<run_id>/plan.json
```

在独立 service 环境中预先注入密钥，或通过受控 service credential 配置。不要把密钥写进 shell history、unit 文件、git、JSON 或交付记录。对实际环境先用受控 systemd unit 模板核对 `sys.stdout` 日志位置和 `systemctl show` 的 MainPID/SubState；不得只以 shell 启动返回证明活跃。

该框架不要求反向 SSH 或 Agent 监控来维持下一档。Agent 执行 `status`/`report` 仅做只读查看。

## 恢复和重做

- 相同的、正在运行的队列拒绝第二个属主；已正常停止/完成同一计划重入不会发新请求。
- 异常退出早先留下的状态/部分库必须保留当前目录，经诊断后选择既有合法恢复入口；paired naming 以外的新测量必须新批次。
- 校验失败、模型/路径/hostname/key不符时预拒绝，保持无流量。
- 不把本页作用为允许现在发车。当前桌面交付只意味着代码和文档已离线准备，Linux 和真实生产仍须独立验收。