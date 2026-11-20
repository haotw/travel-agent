"""模型把工具协议写进正文时，任何内部标签和参数都不能发送给前端。"""
from app.services.reply_cleaning import _scrub_leak_text


XML_CALL = """<tool_call>
<function=search_travel_info>
<parameter=query>
天津 文化 美食 景点推荐 2026
</parameter>
</function>
</tool_call>"""


def test_complete_xml_tool_call_block_is_removed():
    raw = f"正在查询\n{XML_CALL}\n\n### 天津\n正常的城市介绍"
    cleaned = _scrub_leak_text(raw)
    assert "tool_call" not in cleaned
    assert "search_travel_info" not in cleaned
    assert "天津 文化 美食" not in cleaned
    assert "### 天津\n正常的城市介绍" in cleaned


def test_multiple_xml_tool_blocks_leave_only_user_facing_text():
    cleaned = _scrub_leak_text(f"{XML_CALL}\n{XML_CALL}\n请确认选择天津和上海。")
    assert cleaned.strip() == "请确认选择天津和上海。"


def test_tool_only_reply_becomes_empty_instead_of_protocol_text():
    assert _scrub_leak_text(XML_CALL).strip() == ""


def test_truncated_xml_tool_block_drops_remaining_internal_arguments():
    truncated = "<tool_call>\n<function=search_travel_info>\n<parameter=query>\n上海景点推荐"
    assert _scrub_leak_text(truncated).strip() == ""


def test_unrelated_html_like_text_is_preserved():
    text = "请打开 <details> 查看天津行程。"
    assert _scrub_leak_text(text) == text

