"""目标范围界定:测试目标是主驱动,素材只作为参考。"""

from __future__ import annotations

from deeptutor.testlab_backend.services.objective_scope import (
    build_scope,
    scope_keywords,
)

CORPUS = """【来源:需求文档】
# 1 用户前台
用户可注册、登录、下单。注册需校验手机号验证码,登录连续失败 5 次锁定 30 分钟。

# 2 管理后台
## 2.1 账号管理
管理员可新增/停用账号,停用后立即踢下线。角色分为超管、运营、审计。

## 2.3 审计日志
所有敏感操作必须记录操作人、IP、时间,日志保留 180 天,不可修改。

# 3 支付网关
对接微信支付与支付宝,支付回调必须幂等,超时 15 秒重试 3 次。

# 4 数据报表
按日/周/月导出 GMV 报表,导出上限 10 万行。
"""


def test_keywords_drop_action_words():
    strong, weak = scope_keywords("编写管理后台模块的测试案例")
    assert strong == ["管理后台"]
    assert weak == ["后台"]


def test_narrow_objective_keeps_only_target_module():
    scope = build_scope("编写管理后台模块的测试案例", CORPUS)

    assert scope.matched is True
    assert scope.match_level == "strong"
    assert "管理后台" in scope.text
    assert "账号管理" in scope.text
    # 子章节继承父标题,不能因为它自身不含"管理后台"就被误排除
    assert "审计日志" in scope.text
    # 目标之外的模块必须被排除
    assert "支付网关" not in scope.text
    assert "数据报表" not in scope.text
    assert "用户前台" not in scope.text
    assert any("支付网关" in title for title in scope.excluded_titles)
    assert scope.in_scope_sections < scope.total_sections


def test_no_match_falls_back_to_full_corpus_without_silent_shrink():
    scope = build_scope("编写会员积分模块的测试案例", CORPUS)

    assert scope.matched is False
    assert scope.match_level == "none"
    assert scope.text == CORPUS.strip()
    assert "未出现" in scope.note
    assert "会员积分" in scope.note


def test_weak_match_tolerates_different_naming():
    corpus = "# 前台商城\n下单流程。\n\n# 后台权限\n角色与菜单配置。\n\n# 开放平台\n网关密钥。\n"
    scope = build_scope("编写管理后台模块的测试案例", corpus)

    assert scope.match_level == "weak"
    assert "后台权限" in scope.text
    assert "前台商城" not in scope.text
    assert "开放平台" not in scope.text


def test_vague_objective_does_not_shrink_material():
    scope = build_scope("写一批测试用例", CORPUS)

    assert scope.keywords == []
    assert scope.text == CORPUS.strip()
    assert "笼统" in scope.note


def test_empty_material_is_stated_explicitly():
    scope = build_scope("编写管理后台模块的测试案例", "")

    assert scope.total_sections == 0
    assert scope.text == ""
    assert "完全由测试目标决定" in scope.note


def test_budget_never_exceeded_and_order_preserved():
    sections = [f"# {i} 管理后台子模块{i}\n" + "规则描述。" * 800 for i in range(6)]
    corpus = "\n\n".join(sections)
    scope = build_scope("管理后台", corpus, budget=5000)

    assert len(scope.text) <= 5000 + 200
    # 选中的片段必须保持原文顺序
    positions = [scope.text.find(f"管理后台子模块{i}") for i in range(6)]
    found = [pos for pos in positions if pos >= 0]
    assert found == sorted(found)


def test_prompt_block_names_excluded_sections():
    scope = build_scope("编写管理后台模块的测试案例", CORPUS)
    block = scope.prompt_block()

    assert "本次生成范围" in block
    assert "已排除的素材章节" in block
    assert "支付网关" in block


def test_prompt_block_without_match_forbids_other_modules():
    scope = build_scope("编写会员积分模块的测试案例", CORPUS)
    block = scope.prompt_block()

    assert "范围完全由测试目标决定" in block
    assert "禁止围绕素材里其它模块建模" in block
