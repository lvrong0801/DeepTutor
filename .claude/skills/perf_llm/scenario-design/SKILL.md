---
name: scenario-design
description: "大模型推理负载建模：token分布、模型部署拓扑、输入互异与请求形态"
---
# 大模型推理场景建模

仅适用 `perf_llm_agent`，不处理普通HTTP事务。

1. 先记录模型/版本、OpenAI兼容端点、推理后端、节点×每节点卡、并行切分、tokenizer和环境来源；未知不能猜。
2. 固定 prompt只做同输入相对观察，不用于普遍容量。容量/拐点需要历史分布或互异prompt，记录输入/输出 token、多轮/单轮和缓存意图。
3. 先单流基线，再按已审核计划逐档。并发是需求映射，不等于QPS；模型排队和长输入预填充不能用瞬时发送率推断。
4. 场景参数来自现有LLM schema：base_url、model、场景已保存凭据、prompt或dataset/tokenizer字段、max_tokens、并发、时长、窗口、采样、冷却。不要创造LLM引擎不支持的请求率、GPU利用率或TTFT字段去“模拟结果”。
5. 数据写perf_llm。sweep、SOAK等只使用现有平台合同与配置；测量控制仍交给自治执行器。产能极限加载 `capacity-framework`，使用固定 DATASET 8K/1K 或 AGENT 五轮形态，不能把同名字段解释为逐档 EvalScope sweep。

输出：模型拓扑摘要、输入分布及缓存策略、测量矩阵、样本量与分位可信度、验证位置和证据清单。不要把外部项目公开 benchmark 写成本项目结果。
