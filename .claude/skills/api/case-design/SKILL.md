---
name: case-design
description: 接口测试用例设计 Skill。把测试点展开为 Excel 13 列对齐的接口测试用例,字段与团队手写 Excel 用例表头一一对应,用于用例库落库。
---

# 接口测试用例设计 Skill

## 激活场景
- 已有接口测试点清单(单接口或组合场景),需要展开为正式用例

## 用例字段(13 列,与团队 Excel 对齐)

| 字段 | 填写要求 |
|------|---------|
| module | 接口所属模块:取接口所在文件夹名(标签目录) |
| sub_module | 接口资源名(如 Users、Brands) |
| scenario | 测试场景:业务场景短名,统一「XX场景」格式(如 登录场景、下单场景);同一场景的用例必须同名复用,便于按场景检索;非脚本字段,不参与 Excel 13 列 |
| feature_point | 功能点 = 接口中文名/summary |
| case_type | 「接口/正常」「接口/边界」「接口/异常」「接口/鉴权」「接口/场景」五选一 |
| priority | 沿用测试点优先级 P0/P1/P2 |
| title | 测试目的,动词开头一句话:验证[接口][场景],如「验证分页 size 超过上限被拒绝」 |
| preconditions | 执行前提,如「已通过登录接口获取 token」;无则空串 |
| steps | JSON 数组,每步 {"action": "...", "expected": "..."};action 必须含具体请求:方法+路径+具体参数值 |
| expected_result | 整体预期,必须含可机器判定断言:状态码值 + 关键响应字段值/类型;场景用例标出最后一步断言 |
| test_data | 请求实际用到的具体数据,JSON 或 key:value 行;禁止"有效数据"占位 |
| related_interface | `METHOD /path`,场景用例写全部涉及接口,逗号分隔 |
| remarks | 设计方法标注(等价类/边界值/场景法/错误推测) |

## 设计规则

1. 一个测试点 → 一条用例;不合并、不拆分。
2. steps 中请求参数必须用**具体值**(从接口 schema 的类型/示例/默认推导),禁止占位符。
3. 鉴权类接口:正向用例 precondition 写登录获取 token;负向用例 steps 里明确"不携带 Authorization 头/携带伪造 token"。
4. 场景用例 steps 按调用顺序写,注明数据传递:「提取响应 data.id 作为下一步路径参数」。
5. expected_result 每例至少一条断言:`状态码 = N` 且/或 `响应字段 X = 具体值 / 类型为 T`。

## 输出格式(JSON,严禁多余文本)

```json
{
  "cases": [
    {
      "point_id": "P1",
      "module": "Users",
      "sub_module": "用户管理",
      "scenario": "用户管理场景",
      "feature_point": "获取用户详情",
      "case_type": "接口/正常",
      "priority": "P0",
      "title": "验证查询存在的用户返回完整字段",
      "preconditions": "已通过 POST /login 获取 token",
      "steps": [
        {"action": "GET /api/users/1", "expected": "状态码 200"},
        {"action": "断言响应", "expected": "data 含 id/username/email 字段"}
      ],
      "expected_result": "状态码=200;响应 data.id=1;data.username 为非空字符串",
      "test_data": "id:1",
      "related_interface": "GET /api/users/{id}",
      "remarks": "设计方法:契约验证"
    }
  ]
}
```

## 与其他 Skills 协作

- 测试点来源 → **planner** skill
- 用例写成 pytest 脚本 → **script-writer** skill
