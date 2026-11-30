// Auto-generated from Grafana — total 27 dashboards.
// 更新方式: python scripts/fetch_grafana_dashboards.py
// 若 Grafana 上加了新 dashboard, 重跑脚本刷新本文件。
//
// 嵌入前提: Grafana 服务端 security.allow_embedding = true。
// 若 anonymous 关闭, 浏览器/iframe 必须先登录拿到 grafana_session cookie,
// 否则会被 302 导到 /login。

export interface GrafanaDashboardMeta {
  uid: string;
  title: string;
  group: string;
  url: string;
}

export const GRAFANA_BASE = process.env.NEXT_PUBLIC_GRAFANA_BASE || "http://10.99.134.3:3000";

export const GRAFANA_DASHBOARDS: GrafanaDashboardMeta[] = [
  {
    "uid": "3faidY24k",
    "title": "2 - BMC overview",
    "group": "BMC 硬件",
    "url": "/d/3faidY24k/2-bmc-overview"
  },
  {
    "uid": "YVz226S4z",
    "title": "2.1-BMC",
    "group": "BMC 硬件",
    "url": "/d/YVz226S4z/2-1-bmc"
  },
  {
    "uid": "ae1q0f1m5ys5cc",
    "title": "2.2-BMC Status",
    "group": "BMC 硬件",
    "url": "/d/ae1q0f1m5ys5cc/2-2-bmc-status"
  },
  {
    "uid": "ef780525-b76a-4591-97a7-bf4719954376",
    "title": "mm - BMC overview Copy",
    "group": "BMC 硬件",
    "url": "/d/ef780525-b76a-4591-97a7-bf4719954376/mm-bmc-overview-copy"
  },
  {
    "uid": "da9aa4ca-33c7-4331-86df-ea1790c4e5eb",
    "title": "6- GPU 利用率",
    "group": "GPU 其他",
    "url": "/d/da9aa4ca-33c7-4331-86df-ea1790c4e5eb/6-gpu-e588a9-e794a8-e78e87"
  },
  {
    "uid": "sglang",
    "title": "SGLang Dashboard (GPUStack Style)",
    "group": "GPU 其他",
    "url": "/d/sglang/sglang-dashboard-gpustack-style"
  },
  {
    "uid": "sglang-gpustack",
    "title": "SGLang Dashboard (GPUStack Style)",
    "group": "GPU 其他",
    "url": "/d/sglang-gpustack/sglang-dashboard-gpustack-style"
  },
  {
    "uid": "sglang-gpu",
    "title": "SGLang Dashboard (GPUStack Style)",
    "group": "GPU 其他",
    "url": "/d/sglang-gpu/sglang-dashboard-gpustack-style"
  },
  {
    "uid": "c029b76f-b0f0-43cd-84e5-aaa50713fbc2",
    "title": "mm-1208-8GPU",
    "group": "GPU 其他",
    "url": "/d/c029b76f-b0f0-43cd-84e5-aaa50713fbc2/mm-1208-8gpu"
  },
  {
    "uid": "gpu-card",
    "title": "GPU 单卡详情",
    "group": "GPU 节点/单卡",
    "url": "/d/gpu-card/gpu-e58d95-e58da1-e8afa6-e68385"
  },
  {
    "uid": "gpu-node",
    "title": "GPU 节点详情",
    "group": "GPU 节点/单卡",
    "url": "/d/gpu-node/gpu-e88a82-e782b9-e8afa6-e68385"
  },
  {
    "uid": "nvidia_gpu_metrics",
    "title": "Nvidia GPU Metrics",
    "group": "GPU 节点/单卡",
    "url": "/d/nvidia_gpu_metrics/nvidia-gpu-metrics"
  },
  {
    "uid": "gpu-fleet-overview",
    "title": "GPU Fleet Overview",
    "group": "GPU 集群/机队",
    "url": "/d/gpu-fleet-overview/gpu-fleet-overview"
  },
  {
    "uid": "gpu-fleet",
    "title": "GPU Fleet Overview",
    "group": "GPU 集群/机队",
    "url": "/d/gpu-fleet/gpu-fleet-overview"
  },
  {
    "uid": "gpu-cluster",
    "title": "GPU 集群总览",
    "group": "GPU 集群/机队",
    "url": "/d/gpu-cluster/gpu-e99b86-e7bea4-e680bb-e8a788"
  },
  {
    "uid": "llm-inference-sglang-vllm",
    "title": "LLM Inference Dashboard (SGLang / vLLM)",
    "group": "SGLang 推理",
    "url": "/d/llm-inference-sglang-vllm/llm-inference-dashboard-sglang-vllm"
  },
  {
    "uid": "sglang-monitor",
    "title": "SGLang Monitor",
    "group": "SGLang 推理",
    "url": "/d/sglang-monitor/sglang-monitor"
  },
  {
    "uid": "cf6a2228-f5f6-4250-be8a-1033dfa307fb",
    "title": "3 - SNMP overview",
    "group": "SNMP 网络",
    "url": "/d/cf6a2228-f5f6-4250-be8a-1033dfa307fb/3-snmp-overview"
  },
  {
    "uid": "Fi96pMWGk",
    "title": "3.1-SNMP Interface Detail",
    "group": "SNMP 网络",
    "url": "/d/Fi96pMWGk/3-1-snmp-interface-detail"
  },
  {
    "uid": "b281712d-8bff-41ef-9f3f-71ad43c05e9b",
    "title": "vLLM",
    "group": "vLLM 推理",
    "url": "/d/b281712d-8bff-41ef-9f3f-71ad43c05e9b/vllm"
  },
  {
    "uid": "icmp",
    "title": "Blackbox exporter - ICMP检测",
    "group": "主机 Node",
    "url": "/d/icmp/blackbox-exporter-icmpe6a380-e6b58b"
  },
  {
    "uid": "rYdddlPWk",
    "title": "Node Exporter Full",
    "group": "主机 Node",
    "url": "/d/rYdddlPWk/node-exporter-full"
  },
  {
    "uid": "55267775-8782-4045-aca5-cea764f9d587",
    "title": "1-概览",
    "group": "总览",
    "url": "/d/55267775-8782-4045-aca5-cea764f9d587/1-e6a682-e8a788"
  },
  {
    "uid": "700eb67f-9b33-47e6-9e4d-a4bcc970e00c",
    "title": "1-概览 Copy song",
    "group": "总览",
    "url": "/d/700eb67f-9b33-47e6-9e4d-a4bcc970e00c/1-e6a682-e8a788-copy-song"
  },
  {
    "uid": "smg-overview",
    "title": "SMG 网关总览",
    "group": "网关",
    "url": "/d/smg-overview/smg-e7bd91-e585b3-e680bb-e8a788"
  },
  {
    "uid": "yRc_Bj2ik",
    "title": "Squid Sample Dashboard",
    "group": "网络出口",
    "url": "/d/yRc_Bj2ik/squid-sample-dashboard"
  },
  {
    "uid": "45861c55-ee13-46af-a5ca-bf056fa8a337",
    "title": "面壁科技电信出口",
    "group": "网络出口",
    "url": "/d/45861c55-ee13-46af-a5ca-bf056fa8a337/a93a450"
  }
];

export const GRAFANA_GROUPS: string[] = ["BMC 硬件", "GPU 其他", "GPU 节点/单卡", "GPU 集群/机队", "SGLang 推理", "SNMP 网络", "vLLM 推理", "主机 Node", "总览", "网关", "网络出口"];
