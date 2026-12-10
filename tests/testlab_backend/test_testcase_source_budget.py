"""生成来源预算契约:长文档不能只留开头,选定内容必须是原文(引用可校验)。"""
from deeptutor.testlab_backend.services import testcase_pipeline as pipeline


def _filler(count: int, size: int = 120) -> list[str]:
    line = "这里是背景描述,只交代项目缘起与干系人,不含任何可验证的需求约束。"
    return [f"背景第{index}段:" + (line * (size // len(line) + 1))[:size] for index in range(count)]


def test_long_source_keeps_relevant_tail_instead_of_first_n_chars():
    text = "\n\n".join(_filler(200))  # ≈ 24k 字,超过单来源预算
    tail = "退款必须校验订单状态,已发货订单不得直接退款,超时 30 分钟视为失败。"
    text = text + "\n\n" + tail
    assert len(text) > pipeline.PER_SOURCE_CHARS

    corpus, notes = pipeline._assemble_corpus(
        [{"kind": "requirement_text", "payload": text}], "退款流程测试"
    )
    assert tail in corpus, "与测试目标强相关的结尾段落不能被截掉"
    assert "选送" in "".join(notes)
    assert len(corpus) <= pipeline.PER_SOURCE_CHARS + 200


def test_short_source_passes_through_verbatim():
    text = "登录必须校验验证码;连续失败 5 次锁定 10 分钟。"
    corpus, notes = pipeline._assemble_corpus(
        [{"kind": "requirement_text", "payload": text}], "登录"
    )
    assert text in corpus
    assert "全文" in "".join(notes)


def test_total_budget_skips_overflowing_source_with_visible_note():
    big = "\n\n".join(_filler(200))  # 每源约 24k 字,单源预算 16k
    sources = [
        {"kind": "requirement_text", "payload": big},
        {"kind": "existing_cases", "payload": big},
        {"kind": "chat_notes", "payload": big},
    ]
    corpus, notes = pipeline._assemble_corpus(sources, "任意目标")
    assert len(corpus) <= pipeline.MAX_SOURCE_CHARS + 600
    # 第三个来源只能拿到剩余预算,必须在 notes 里说明"只选送了一段"
    assert len(notes) == 3
    assert "选送 1/" in notes[2]


def test_selected_chunks_keep_relevant_blocks_in_document_order():
    blocks = [
        "第{}段:".format(index)
        + f"必须支持功能{index},异常时返回错误码 E{index:03d},超时重试 3 次。"
        + "无关描述占位。" * 120
        for index in range(20)
    ]
    text = "\n\n".join(blocks)
    selected, kept, total = pipeline._select_relevant_chunks(text, 4000, "功能 17 异常 E017")
    assert kept < total, "预算不足时必须只选部分块"
    indexes = [int(part.split("段")[0].replace("第", "")) for part in selected.split("\n\n")]
    assert indexes == sorted(indexes)
    assert 17 in indexes, "与目标相关的块必须被选中"
