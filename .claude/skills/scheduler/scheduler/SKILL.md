---
name: scheduler
description: 定时回归任务设计方法论——模块与目标类型映射、频率与轮次经验法则(冒烟回归/全量回归/压测)、环境数据集挂法、典型方案模板、防呆清单。当用户要「设计一套定时回归方案」时照此执行,简单 CRUD 不必读。
---

# 定时任务设计规范(测试计划)

## 模块与目标类型映射(挑目标按这个对号)

| 模块 | target_type | 跑什么 | 结果落哪 |
|---|---|---|---|
| api | `api_scenarios` | 场景名下 api_cases 的 pytest 脚本,逐个执行 | APITestRun → 报告页 API 分类 |
| api | `test_scenarios` | TS 编排场景(步骤+数据映射),可挂环境数据集 url/账号 | ScenarioRun |
| web | `sub_functions` | 该子功能下全部 web_tests 套件 | WebTestRun → 报告页 Web 分类 |
| perf | `scenarios` | 启动业务压测(Locust)——只启动不等待 | PerfRun → 性能报告页 |

**挑选流程**:用户给了名字不说 id → 先 `list_targets(module)` 看清单,把所选目标名复述给用户确认数量,再建任务。
**没有目标的模块**:直接告诉用户「该类型下暂无目标——请先回对应模块生成」,不要硬编 id。

## 频率怎么定(经验法则)

- **冒烟回归**(几点接入验证):每天定点,如「每天 03:00」或「每天 03:30」;或「每2小时」
- **全量回归**(整套业务流):「每天 02:00」凌晨跑;轮次不限或给个大上限
- **压测**:不建议高频——压测有资源占用,用「每天一次」够,CR 前临时「仅一次」
- **CI 式**:「每10分钟」仅适合秒级的轻接口冒烟,别压长流程
- **尽快跑一次**:「仅一次 <当前时间>」(不留调度残留,跑完任务自动 completed)

## 轮次上限语义

- max_rounds 空 = 不限;设了 N 则跑满转 completed,不再参与调度(改配置自动复活,轮次不重置)
- 「仅一次」任务跑完自动 completed,不用重置

## 环境数据集(仅 api + test_scenarios)

target_config.dataset_name:项目「数据集」页 json 类数据集的名称(含 url/username/password),
执行时优于显式 base_url/variables 自动补齐。挂数据集是首选——环境改了只动数据集,不动任务。

## 典型方案模板

1. **冒烟回归**:api + api_scenarios,选「登录场景」,每天 03:00,不限轮
2. **编排回归**:api + test_scenarios,全部 TS 场景,每天 02:00,dataset_name=测试环境url及账号
3. **Web 巡检**:web + sub_functions,核心夹,每6小时
4. **性能门禁**:perf + scenarios,LLM 场景,每天 04:00(注意别和业务压测同时段撞车)

## 防呆清单

- 重名任务会直接 409;推荐名称带模块与频率语义(如「登录场景每天03点回归」)
- 目标 id 用逗号分隔传给 create;别猜 id,错了工具会逐条报
- 删除任务连带历史,删之前必须向用户复述任务名+历史条数并让TA确认
- 任务跑 errored:先 `list_task_runs` 看 summary 里每条 detail 判断是环境/脚本/编排问题,再决定引导哪个模块修
