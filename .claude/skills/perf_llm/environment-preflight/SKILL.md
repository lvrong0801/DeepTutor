---
name: environment-preflight
description: "模型端点、tokenizer、输入和算力拓扑的无流量核验"
---
# 执行前无流量检查

1. `get_perf_scenario_detail`确认实际模型与类别为llm，而非相似名称的HTTP业务或agent场景。
2. OpenAI端点、模型与token输入相互配合。真实登录/生产key只读场景字段，不出现在回复/代码/日志。
3. prompt/tokenizer与数据集来源属于perf_llm或历史perf只读兼容；同prompt基线标明缓存局限。
4. 记录实际模型部署资料是否缺失，任何GPU/节点/并行切分信息未由工具证实就列为待核实。
5. 工具只读查询已登记infra目标。不是“未连接就SSH下安装CUDA/AIPerf”，不要发metrics探测器充当压测报告。

口令含“设计并且直接压测”时，先补齐本清单，再调用唯一`run_perf_scenario`；不要生造cURL/tier命令。

产能极限追加使用 `capacity-framework` Skill：只有用户本轮明确要求真实执行才可调用 `run_perf_scenario`。先核验 `engine=capacity_framework`、`forms` 至少选择 dataset/agent 之一、负载机真实 `expected_hostname` 和每个形态 plan 的真实 usage 校准。DATASET token 可自定义，阶梯描述先经过 `perf_capacity.parse_schedule` 确定性校验。没有校准时准备/报告校验可以执行，但不能请求同档重试或自动补样本。这里不是 Linux/systemd 已实机验收的替代声明。
