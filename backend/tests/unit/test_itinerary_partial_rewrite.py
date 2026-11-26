"""行程失败只重写那一天：认出问题天数 + 底稿合并（纯函数）"""
from app.tools.itinerary_tools import _merge_day_draft, _rewrite_days


def test_rewrite_days_from_gaps_and_short():
    assert _rewrite_days(["补第 3 天上午"], []) == {3}
    assert _rewrite_days([], ["第 2 天下午「逛街」12 字"]) == {2}
    assert _rewrite_days(["补第 1 天"], ["第 4 天下午「博物馆」20 字"]) == {1, 4}


def test_merge_day_draft_keeps_unsent_days():
    draft = [{"day": 1, "morning": "a"}, {"day": 2, "morning": "b"}, {"day": 3, "morning": "c"}]
    submitted = [{"day": 3, "morning": "C"}]
    merged = _merge_day_draft(draft, submitted)
    assert [d["day"] for d in merged] == [1, 2, 3]
    assert merged[2]["morning"] == "C"  # 重交的覆盖
    assert merged[0]["morning"] == "a"  # 没交的沿用底稿


def test_merge_day_draft_without_draft_sorts_days():
    merged = _merge_day_draft([], [{"day": 2, "x": 2}, {"day": 1, "x": 1}])
    assert [d["day"] for d in merged] == [1, 2]
