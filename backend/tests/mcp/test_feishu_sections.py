from __future__ import annotations

import pytest

from app.mcp_servers._common import ToolFault
from app.mcp_servers.feishu_server import (
    detect_heading,
    extract_section,
    normalise_section_text,
)

RUNBOOK = "\n".join(
    [
        "支付服务数据库连接池耗尽排障手册",
        "一、故障现象",
        "告警时间窗内 timeout 与 connection pool wait 明显升高。",
        "二、排查步骤",
        "1. 确认数据库当前连接数是否接近上限",
        "2. 检查慢查询与等待队列",
        "（1）核对连接池配置",
        "（2）核对数据库最大连接数",
        "三、回滚方案",
        "回滚最近一次应用发布并观察恢复情况。",
        "四、升级与联系",
        "联系值班负责人。",
    ]
)

MARKDOWN_DOC = "\n".join(
    [
        "# Runbook",
        "Intro text.",
        "## Diagnosis",
        "Check the connection pool.",
        "### Details",
        "Pool numbers go here.",
        "## Rollback",
        "Revert the last deployment.",
    ]
)

PLAIN_DOC = "\n".join(
    [
        "支付服务排障手册",
        "故障现象",
        "连接池等待升高。",
        "排查步骤",
        "检查当前连接数。",
        "回滚方案",
        "回滚应用。",
    ]
)


@pytest.mark.parametrize(
    ("line", "level", "title"),
    [
        ("# 概述", 1, "概述"),
        ("### 细节", 3, "细节"),
        ("## Rollback ##", 2, "Rollback"),
        ("一、故障现象", 1, "故障现象"),
        ("第一部分 概述", 1, "概述"),
        ("第二节 排查", 2, "排查"),
        ("1.1 检查连接池", 2, "检查连接池"),
        ("1.1.2 核对参数", 3, "核对参数"),
        ("1. 检查连接", 2, "检查连接"),
        ("（1）核对配置", 3, "核对配置"),
        ("(2) 核对参数", 3, "核对参数"),
        ("【故障现象】", 1, "故障现象"),
    ],
)
def test_detect_heading_levels(line: str, level: int, title: str) -> None:
    heading = detect_heading(line, 3)
    assert heading is not None
    assert heading.index == 3
    assert heading.level == level
    assert heading.title == title
    assert heading.raw == line.strip()


@pytest.mark.parametrize(
    "line",
    [
        "",
        "   ",
        "普通正文一行",
        "- 列表项",
        "* 列表项",
        "1.5倍超时仍然存在",
        "##没有空格的标签",
        "#hashtag",
        "```",
        "一、",
        "1. ",
        "（1）",
        "【】",
        "2026-12-19 10:00:00 日志行",
        "很长的标题" + "甲" * 200,
    ],
)
def test_non_heading_lines_are_not_detected(line: str) -> None:
    assert detect_heading(line, 0) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("一、故障现象", "故障现象"),
        ("# 1.1 排查步骤", "排查步骤"),
        ("【回滚方案】", "回滚方案"),
        ("第二部分 排查", "排查"),
        ("（二） 升级", "升级"),
        ("  1.  检查连接  ", "检查连接"),
        ("  Rollback   Plan ", "rollback plan"),
        ("1.5倍超时", "1.5倍超时"),
        ("普通正文", "普通正文"),
    ],
)
def test_normalise_section_text(text: str, expected: str) -> None:
    assert normalise_section_text(text) == expected


def test_extract_chinese_section_stops_at_next_top_level_heading() -> None:
    selected, matched, outline, outline_truncated = extract_section(RUNBOOK, "二、排查步骤")

    assert matched.raw == "二、排查步骤"
    assert matched.level == 1
    assert selected == "\n".join(
        [
            "二、排查步骤",
            "1. 确认数据库当前连接数是否接近上限",
            "2. 检查慢查询与等待队列",
            "（1）核对连接池配置",
            "（2）核对数据库最大连接数",
        ]
    )
    assert "三、回滚方案" not in selected
    assert outline == [
        "一、故障现象",
        "二、排查步骤",
        "1. 确认数据库当前连接数是否接近上限",
        "2. 检查慢查询与等待队列",
        "（1）核对连接池配置",
        "（2）核对数据库最大连接数",
        "三、回滚方案",
        "四、升级与联系",
    ]
    assert outline_truncated is False


@pytest.mark.parametrize(
    "query",
    ["排查步骤", "二、排查步骤", "2. 排查步骤", "# 二、排查步骤"],
)
def test_section_lookup_accepts_stripped_numbering_and_markdown(query: str) -> None:
    selected, matched, _outline, _truncated = extract_section(RUNBOOK, query)
    assert matched.raw == "二、排查步骤"
    assert selected.startswith("二、排查步骤\n1. 确认数据库当前连接数是否接近上限")
    assert "三、回滚方案" not in selected


def test_extract_other_chinese_sections() -> None:
    selected, matched, _outline, _truncated = extract_section(RUNBOOK, "故障现象")
    assert matched.raw == "一、故障现象"
    assert selected == "一、故障现象\n告警时间窗内 timeout 与 connection pool wait 明显升高。"

    selected, matched, _outline, _truncated = extract_section(RUNBOOK, "回滚方案")
    assert matched.raw == "三、回滚方案"
    assert selected == "三、回滚方案\n回滚最近一次应用发布并观察恢复情况。"

    selected, matched, _outline, _truncated = extract_section(RUNBOOK, "四、升级与联系")
    assert matched.raw == "四、升级与联系"
    assert selected == "四、升级与联系\n联系值班负责人。"


def test_markdown_sections_respect_hierarchy() -> None:
    selected, matched, outline, _truncated = extract_section(MARKDOWN_DOC, "Diagnosis")
    assert matched.raw == "## Diagnosis"
    assert matched.level == 2
    assert selected == "## Diagnosis\nCheck the connection pool.\n### Details\nPool numbers go here."
    assert "## Rollback" not in selected

    selected, matched, _outline, _truncated = extract_section(MARKDOWN_DOC, "Details")
    assert matched.raw == "### Details"
    assert selected == "### Details\nPool numbers go here."

    selected, matched, _outline, _truncated = extract_section(MARKDOWN_DOC, "# Runbook")
    assert matched.raw == "# Runbook"
    assert selected == MARKDOWN_DOC

    selected, matched, _outline, _truncated = extract_section(MARKDOWN_DOC, "Rollback")
    assert matched.raw == "## Rollback"
    assert selected == "## Rollback\nRevert the last deployment."
    assert outline == ["# Runbook", "## Diagnosis", "### Details", "## Rollback"]


def test_plain_text_heading_fallback_uses_title_like_boundary() -> None:
    selected, matched, outline, _truncated = extract_section(PLAIN_DOC, "排查步骤")
    assert matched.raw == "排查步骤"
    assert selected == "排查步骤\n检查当前连接数。"
    assert outline == []

    selected, matched, _outline, _truncated = extract_section(PLAIN_DOC, "故障现象")
    assert matched.raw == "故障现象"
    assert selected == "故障现象\n连接池等待升高。"

    selected, matched, _outline, _truncated = extract_section(PLAIN_DOC, "回滚方案")
    assert matched.raw == "回滚方案"
    assert selected == "回滚方案\n回滚应用。"


def test_plain_text_heading_fallback_stops_at_detected_heading() -> None:
    doc = "前言\n内容。\n补充说明\n正文。\n一、下一步\n执行。\n"

    selected, matched, outline, _truncated = extract_section(doc, "补充说明")

    assert matched.raw == "补充说明"
    assert selected == "补充说明\n正文。"
    assert outline == ["一、下一步"]


def test_first_plain_line_can_be_selected() -> None:
    selected, matched, _outline, _truncated = extract_section(RUNBOOK, "支付服务数据库连接池耗尽排障手册")
    assert matched.raw == "支付服务数据库连接池耗尽排障手册"
    assert selected == "支付服务数据库连接池耗尽排障手册"


@pytest.mark.parametrize("query", ["不存在的章节", "五、附录", "一、", "1.", "   "])
def test_missing_or_degenerate_sections_raise_not_found(query: str) -> None:
    with pytest.raises(ToolFault) as exc_info:
        extract_section(RUNBOOK, query)

    assert exc_info.value.code == "FEISHU_SECTION_NOT_FOUND"
    assert exc_info.value.category == "not_found"


def test_outline_is_capped_at_one_hundred_headings() -> None:
    doc = "\n".join(f"# Heading {index}\nbody {index}" for index in range(105))

    selected, matched, outline, outline_truncated = extract_section(doc, "Heading 50")

    assert matched.raw == "# Heading 50"
    assert selected == "# Heading 50\nbody 50"
    assert len(outline) == 100
    assert outline[0] == "# Heading 0"
    assert outline[-1] == "# Heading 99"
    assert outline_truncated is True
