---
name: gpu-telemetry
description: 压测时服务端 GPU 遥测一体化——执行期间每 10s SSH 采样 nvidia-smi 设备层指标并落 run.metrics.gpu_telemetry;吞吐拐点数据被热降频/显存压力甩锅时的判读规则
---

# 服务端 GPU 遥测

> 参考 NVIDIA genai-perf + DCGM 的思路:请求侧吞吐只有一半的故事——服务端 GPU/显存/功耗/温度是另一半。

## 开启方式

llm 场景 config 增加 `gpu_telemetry_target` = infra 工具库 ssh 目标名(workspace `/infra-tools` 配置的 ssh 条目,与 base_url 同机种就行)。执行期间每 10s 采样:

```
nvidia-smi --query-gpu=utilization.gpu,utilization.memory,power.draw,temperature.gpu --format=csv,noheader,nounits
```

`run.metrics.gpu_telemetry` 落采样汇总:`samples / avg_util_pct / max_util_pct / avg_mem_pct / max_power_w / max_temp_c`,性能报告/sweep 汇总报告都有专块显示。**采样失败不扩散**(抽样落 errors 不挡压测主链)。

## 判读规则(拐点怪味时)

| 信号 | 结论 |
|---|---|
| max_util_pct 长期 100% 且吞吐爬坡不再涨 | 算力拐点成立,曲线是算力受限 |
| util 中段跳水 + max_temp_c ≥ 83°C | 热降频,拐点靠后(服务的 task 压力打转) |
| 显存 avg_mem_pct 梯升 > 90% 且 error 涨 | KV/OOM 泄漏型,不是算力拐点 |
| max_util_pct ≤ 30% 且 error_rate ≥ 50% | 上游限流/网关 key,与 GPU 无关 |

先配好 infra ssh 目标(host 登录态试通),开出 telemetry 再跑容量扫描。没开 telemetry 时拐点数据别一来就下结论上报服务器压力检查。