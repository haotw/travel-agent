"""对比两份端到端评测指标，判断「变好还是变坏」

用法（在 backend 目录）：
    python evaluation/compare_metrics.py baseline.json after.json
    python evaluation/compare_metrics.py baseline.json after.json --out compare.md

两份 JSON 都来自 evaluation/test_e2e.py 写出的 e2e_metrics.json：
- baseline：main 分支跑出来的
- after：当前分支跑出来的

判据（对应「分支对比 + 门禁」）
----------------------------
- 硬指标（hard 里的布尔项）：True→False 记为「退步」，有任何退步退出码 1（门禁不通过）；
  False→True 记为「变好」；
- 软指标（soft 里的 0~1 分数）：下降 ≥ 0.05 记为「下降」（警告，不拦）；
  上升 ≥ 0.05 记为「提升」；中间算噪声；
- 耗时：上涨 > 20% 警告。

退出码：0 = 没有硬退步；1 = 有硬退步；2 = 文件读不了/格式不对。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Windows 控制台默认 GBK，报告里的中文和符号会报 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # 不是 TextIOWrapper 时跳过
        pass

# 软指标容忍带：小于这个差值当模型随机波动，不报警
SOFT_TOLERANCE = 0.05
# 耗时上涨告警线
SLOW_RATIO = 1.2


def load(path: Path) -> dict[str, dict]:
    """读 JSON，按 id 建索引；读不了就报错退出"""
    if not path.exists():
        print(f"读不到文件：{path}", file=sys.stderr)
        raise SystemExit(2)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"解析失败：{path}：{exc}", file=sys.stderr)
        raise SystemExit(2)
    return {row["id"]: row for row in rows if isinstance(row, dict) and row.get("id")}


def compare_soft(before: dict, after: dict) -> list[tuple[str, str, float, float, float]]:
    """逐项比较软分，返回 (id, 指标名, 旧分, 新分, 差值)"""
    out = []
    for case_id in sorted(set(before) | set(after)):
        b = before.get(case_id) or {}
        a = after.get(case_id) or {}
        for name in sorted(set(b.get("soft") or {}) | set(a.get("soft") or {})):
            old = float((b.get("soft") or {}).get(name, 0))
            new = float((a.get("soft") or {}).get(name, 0))
            out.append((case_id, name, old, new, round(new - old, 4)))
    return out


def compare_hard(before: dict, after: dict) -> tuple[list[str], list[str]]:
    """返回 (退步项, 进步项)，每项写成可读的一句话"""
    regressions, improvements = [], []
    for case_id in sorted(set(before) | set(after)):
        b = (before.get(case_id) or {}).get("hard") or {}
        a = (after.get(case_id) or {}).get("hard") or {}
        for name in sorted(set(b) | set(a)):
            old, new = bool(b.get(name)), bool(a.get(name))
            if old and not new:
                regressions.append(f"{case_id}.{name}: 通过 → 未通过")
            elif new and not old:
                improvements.append(f"{case_id}.{name}: 未通过 → 通过")
    return regressions, improvements


def build_report(before: dict, after: dict) -> str:
    """生成 markdown 报告"""
    lines = ["# 端到端评测对比", ""]

    # 汇总表
    lines += ["| 用例 | 硬指标 | 软分均分 | 耗时 |", "|---|---|---|---|"]
    for case_id in sorted(set(before) | set(after)):
        b = before.get(case_id) or {}
        a = after.get(case_id) or {}
        b_hard = sum(1 for v in (b.get("hard") or {}).values() if v)
        a_hard = sum(1 for v in (a.get("hard") or {}).values() if v)
        b_soft = (b.get("soft") or {}).values()
        a_soft = (a.get("soft") or {}).values()
        b_avg = round(sum(b_soft) / len(b_soft), 3) if b_soft else 0
        a_avg = round(sum(a_soft) / len(a_soft), 3) if a_soft else 0
        lines.append(
            f"| {case_id} | {b_hard} → {a_hard} | {b_avg} → {a_avg} | "
            f"{b.get('seconds', 0)}s → {a.get('seconds', 0)}s |"
        )

    # 硬指标
    regressions, improvements = compare_hard(before, after)
    lines += ["", "## 硬指标", ""]
    if regressions:
        lines.append("**退步（门禁不通过）：**")
        lines += [f"- {item}" for item in regressions]
    if improvements:
        lines.append("**变好：**")
        lines += [f"- {item}" for item in improvements]
    if not regressions and not improvements:
        lines.append("无变化。")

    # 软指标
    lines += ["", "## 软指标", ""]
    soft = compare_soft(before, after)
    notable = [row for row in soft if abs(row[4]) >= SOFT_TOLERANCE]
    if notable:
        lines += ["| 用例 | 维度 | 旧 → 新 | 差值 |", "|---|---|---|---|"]
        for case_id, name, old, new, diff in notable:
            mark = "↓" if diff < 0 else "↑"
            lines.append(f"| {case_id} | {name} | {old} → {new} | {mark} {diff:+.3f} |")
    else:
        lines.append(f"无超过 ±{SOFT_TOLERANCE} 的变化（视为随机波动）。")

    # 耗时
    slow = []
    for case_id in sorted(set(before) | set(after)):
        b = float((before.get(case_id) or {}).get("seconds") or 0)
        a = float((after.get(case_id) or {}).get("seconds") or 0)
        if b > 0 and a > b * SLOW_RATIO:
            slow.append(f"{case_id}: {b}s → {a}s")
    if slow:
        lines += ["", "## 耗时警告", ""]
        lines += [f"- {item}" for item in slow]

    # 结论
    lines += ["", "## 结论", ""]
    if regressions:
        lines.append(f"❌ 有 {len(regressions)} 项硬指标退步，按门禁应阻止合并。")
    elif slow:
        lines.append("⚠️ 硬指标无退步，但有耗时上涨，建议人工确认。")
    else:
        lines.append("✅ 硬指标无退步，可以合并。")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="对比两份端到端评测指标")
    parser.add_argument("baseline", type=Path, help="main 分支的 e2e_metrics.json")
    parser.add_argument("after", type=Path, help="当前分支的 e2e_metrics.json")
    parser.add_argument("--out", type=Path, default=None, help="报告输出路径（默认打印到屏幕）")
    args = parser.parse_args()

    before = load(args.baseline)
    after = load(args.after)
    report = build_report(before, after)

    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"报告已写入 {args.out}")
    else:
        print(report)

    regressions, _ = compare_hard(before, after)
    return 1 if regressions else 0


if __name__ == "__main__":
    raise SystemExit(main())
