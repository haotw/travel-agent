# -*- coding: utf-8 -*-
"""生成 RouteMind 的时序图：先出 SVG，再用 Edge 无头模式截成 PNG。

跑法（在 docs/diagrams 下）：
    python build_diagrams.py
只生成 HTML/SVG、不截图时加 --no-png。
"""
import os
import subprocess
import sys

W = 1600
LANE_W, LANE_H, LANE_Y = 300, 78, 140
ROW0, ROW_STEP = 330, 92
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

LANE_FILL = "#F2EDFD"
LANE_STROKE = "#CBB9F0"
INK = "#1F1F1F"
SUB = "#3B3B3B"
FRAME = "#C9B8F0"
FRAME_TEXT = "#6B5AA6"
NOTE_FILL = "#FFF4C6"
NOTE_STROKE = "#E7D28A"
FONT = "'Microsoft YaHei','Segoe UI',sans-serif"


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def wrap(text, cpl):
    """按字数硬换行（中文为主，够用）"""
    out, line = [], ""
    for ch in text:
        line += ch
        if len(line) >= cpl:
            out.append(line)
            line = ""
    if line:
        out.append(line)
    return out


def text_w(s, fs):
    """粗估文字宽度：中文按 1 个字号，西文按 0.55 个字号"""
    return sum(fs * (0.55 if ord(ch) < 128 else 1.0) for ch in s)


def split_label(label, maxw, fs):
    """一行放不下就切成两行，优先在空格、斜杠、中文标点处断开"""
    if text_w(label, fs) <= maxw * 0.9:
        return [label]
    half = len(label) // 2
    best, best_score = half, -10 ** 9
    for i, ch in enumerate(label):
        # 只在空格和中文标点处断；左括号不放候选，免得某一行以「（」收尾
        if ch in " /，、→=：:":
            score = -abs(i - half)
            if score > best_score:
                best, best_score = i, score
    cut = best + 1 if 0 < best < len(label) - 1 else half
    return [label[:cut].strip(), label[cut:].strip()]


class Diagram:
    def __init__(self, title, lanes):
        self.title = title
        self.lanes = lanes
        self.n = len(lanes)
        x0, x1 = 190, W - 190
        self.xs = [x0 + i * ((x1 - x0) / (self.n - 1)) for i in range(self.n)]
        self.y = ROW0
        self.items = []
        self.num = 0

    def _next(self):
        self.num += 1
        return self.num

    def msg(self, a, b, label):
        n = self._next()
        y = self.y
        self.y += ROW_STEP
        self.items.append(("msg", a, b, label, n, y))
        return y

    def selfmsg(self, lane, label):
        n = self._next()
        y = self.y
        self.y += ROW_STEP
        self.items.append(("self", lane, label, n, y))
        return y

    def loop(self, y_first, y_last, cond):
        self.items.append(("loop", y_first, y_last, cond))

    def note(self, text):
        y = self.y
        self.y += 100
        self.items.append(("note", text, y))

    def key(self, text):
        self.items.append(("key", text))

    # ---------- 画 ----------
    def render(self):
        loop_bottom = 0
        for it in self.items:
            if it[0] == "loop":
                loop_bottom = max(loop_bottom, it[2] + 44)
        H = max(self.y + 8, loop_bottom) + 96
        key_txt = next((it[1] for it in self.items if it[0] == "key"), "")
        key_lines = wrap(key_txt, 62)
        H = max(H, H - 40 + len(key_lines) * 30 + 40)

        p = []
        p.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
                 f'viewBox="0 0 {W} {H}" font-family="{FONT}">')
        p.append('<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
                 'markerHeight="7" orient="auto-start-reverse">'
                 f'<path d="M0,0 L10,5 L0,10 z" fill="{INK}"/></marker></defs>')
        p.append(f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>')

        # 标题
        p.append(f'<text x="40" y="62" font-size="34" font-weight="700" fill="#111">{esc(self.title)}</text>')
        p.append(f'<line x1="40" y1="80" x2="150" y2="80" stroke="#D9CCF2" stroke-width="4"/>')

        # 生命线
        for cx in self.xs:
            p.append(f'<line x1="{cx:.1f}" y1="{LANE_Y + LANE_H}" x2="{cx:.1f}" y2="{H - 70}" '
                     f'stroke="{LANE_STROKE}" stroke-width="2"/>')

        # 泳道头
        for cx, name in zip(self.xs, self.lanes):
            p.append(f'<rect x="{cx - LANE_W / 2:.1f}" y="{LANE_Y}" width="{LANE_W}" height="{LANE_H}" '
                     f'rx="6" fill="{LANE_FILL}" stroke="{LANE_STROKE}" stroke-width="1.5"/>')
            p.append(f'<text x="{cx:.1f}" y="{LANE_Y + 48}" font-size="20" fill="#1A1A1A" '
                     f'text-anchor="middle">{esc(name)}</text>')

        # 循环框
        for it in self.items:
            if it[0] != "loop":
                continue
            _, y1, y2, cond = it
            left = self.xs[1] - 110
            right = self.xs[-1] + 130
            top, bot = y1 - 56, y2 + 44
            p.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" height="{bot - top:.1f}" '
                     f'rx="10" fill="none" stroke="{FRAME}" stroke-width="1.6" stroke-dasharray="7 7"/>')
            p.append(f'<path d="M{left:.1f},{top + 10:.1f} a10,10 0 0 1 10,-10 h58 v30 h-68 z" '
                     f'fill="#F7F3FE" stroke="{FRAME}" stroke-width="1.6"/>')
            p.append(f'<text x="{left + 39:.1f}" y="{top + 20:.1f}" font-size="17" font-weight="700" '
                     f'fill="{FRAME_TEXT}" text-anchor="middle">loop</text>')
            p.append(f'<text x="{right - 20:.1f}" y="{top + 24:.1f}" font-size="17" fill="{FRAME_TEXT}" '
                     f'text-anchor="end">{esc(cond)}</text>')

        # 消息 / 自言自语
        for it in self.items:
            if it[0] == "msg":
                _, a, b, label, n, y = it
                x1, x2 = self.xs[a], self.xs[b]
                d = 1 if x2 > x1 else -1
                p.append(f'<line x1="{x1 + d * 6:.1f}" y1="{y}" x2="{x2 - d * 8:.1f}" y2="{y}" '
                         f'stroke="{INK}" stroke-width="1.8" marker-end="url(#ah)"/>')
                p.append(f'<circle cx="{x1 + d * 26:.1f}" cy="{y}" r="13" fill="{INK}"/>')
                p.append(f'<text x="{x1 + d * 26:.1f}" y="{y + 5}" font-size="15" font-weight="700" '
                         f'fill="#FFFFFF" text-anchor="middle">{n}</text>')
                lines = split_label(label, abs(x2 - x1) - 16, 18.5)
                for i, ln in enumerate(lines):  # 多行时往上摞，往上一行是上一行标签下方
                    p.append(f'<text x="{(x1 + x2) / 2:.1f}" y="{y - 15 - (len(lines) - 1 - i) * 24:.1f}" '
                             f'font-size="18.5" fill="{SUB}" text-anchor="middle">{esc(ln)}</text>')
            elif it[0] == "self":
                _, lane, label, n, y = it
                x = self.xs[lane]
                # 最右边那条泳道没地方往右画，改画在左边，标签右对齐
                side = 1 if lane < self.n - 1 else -1
                tip = x + side * 6
                if side > 0:
                    p.append(f'<path d="M{x + 2:.1f},{y - 12} H{x + 66:.1f} V{y + 18} H{tip:.1f}" '
                             f'fill="none" stroke="{INK}" stroke-width="1.8" marker-end="url(#ah)"/>')
                    p.append(f'<circle cx="{x + 34:.1f}" cy="{y - 12}" r="13" fill="{INK}"/>')
                    p.append(f'<text x="{x + 34:.1f}" y="{y - 7}" font-size="15" font-weight="700" '
                             f'fill="#FFFFFF" text-anchor="middle">{n}</text>')
                    p.append(f'<text x="{x + 82:.1f}" y="{y + 4}" font-size="18.5" fill="{SUB}">{esc(label)}</text>')
                else:
                    p.append(f'<path d="M{x - 2:.1f},{y - 12} H{x - 66:.1f} V{y + 18} H{tip:.1f}" '
                             f'fill="none" stroke="{INK}" stroke-width="1.8" marker-end="url(#ah)"/>')
                    p.append(f'<circle cx="{x - 34:.1f}" cy="{y - 12}" r="13" fill="{INK}"/>')
                    p.append(f'<text x="{x - 34:.1f}" y="{y - 7}" font-size="15" font-weight="700" '
                             f'fill="#FFFFFF" text-anchor="middle">{n}</text>')
                    p.append(f'<text x="{x - 82:.1f}" y="{y + 4}" font-size="18.5" fill="{SUB}" '
                             f'text-anchor="end">{esc(label)}</text>')

        # 注释框
        for it in self.items:
            if it[0] != "note":
                continue
            _, text, y = it
            left = self.xs[1] - 40
            right = self.xs[-1] + 40
            lines = wrap(text, int((right - left - 40) / 20))
            h = 34 + 24 * (len(lines) - 1) + 24
            top = y - h / 2
            p.append(f'<rect x="{left:.1f}" y="{top:.1f}" width="{right - left:.1f}" height="{h:.1f}" '
                     f'rx="6" fill="{NOTE_FILL}" stroke="{NOTE_STROKE}" stroke-width="1.5"/>')
            for i, ln in enumerate(lines):
                p.append(f'<text x="{(left + right) / 2:.1f}" y="{top + 30 + i * 24:.1f}" font-size="19" '
                         f'fill="#4A3A00" text-anchor="middle">{esc(ln)}</text>')

        # 关键点
        for it in self.items:
            if it[0] != "key":
                continue
            base = H - 18 - (len(key_lines) - 1) * 30
            for i, ln in enumerate(key_lines):
                yy = base + i * 30
                if i == 0:
                    p.append(f'<text x="40" y="{yy}" font-size="20" fill="#111">'
                             f'<tspan font-weight="700">关键点：</tspan>{esc(ln)}</text>')
                else:
                    p.append(f'<text x="40" y="{yy}" font-size="20" fill="#111">{esc(ln)}</text>')

        p.append("</svg>")
        return H, "\n".join(p)


def build():
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(here, "png")
    os.makedirs(out, exist_ok=True)

    # ---------- 1. 一轮对话的完整时序 ----------
    d1 = Diagram("1. 一次对话轮次的完整时序", ["前端（Harness）", "后端对话服务", "模型 / 外部工具"])
    d1.msg(0, 1, "POST /messages（原话、表单、会话 id）")
    d1.selfmsg(1, "取最近 4 条历史 + 读会话状态")
    d1.selfmsg(1, "plan_turn：词表 → 门禁 → 路由，定通道")
    y1 = d1.msg(1, 2, "只有 agent / chat / express 才调模型")
    d1.msg(1, 2, "工具调用：车次 / 天气 / 酒店 / 搜索")
    y2 = d1.msg(2, 1, "结构化数据（失败就如实说，不编）")
    d1.loop(y1, y2, "通道执行中")
    d1.selfmsg(1, "渲染正文 + 生成行程清单")
    d1.note("六条通道：direct / weather / lookup / express / agent / chat")
    d1.msg(1, 0, "SSE 事件流：assistant / itinerary / done")
    d1.selfmsg(1, "落库：消息 + extra_info（channel、依据、trace）")
    d1.selfmsg(1, "指标：通道 × 结果、端到端耗时")
    d1.key("通道才是答案的生产者；模型只在 agent / chat / express 里出现。分流只决定「走哪条路」，不做业务。")

    # ---------- 2. 意图识别与通道分发 ----------
    d2 = Diagram("2. 意图识别与通道分发的内部时序",
                 ["调用方（对话服务）", "词表层 intent.py", "分流器 turn_plan.py", "路由模型（千问）"])
    d2.msg(0, 1, "用户这句话")
    d2.selfmsg(1, "扫 13 张词表 + 正则 → UserIntent")
    d2.msg(1, 2, "13 个布尔 + back + 派生判据")
    d2.selfmsg(2, "5 条确定性门禁按优先级短路")
    y1 = d2.msg(2, 3, "状态摘要 + 最近 2 条历史 + 原话")
    y2 = d2.msg(3, 2, "一行「PLAN|理由」或「CHAT|理由」")
    d2.loop(y1, y2, "剩下的才问模型")
    d2.selfmsg(2, "解析失败或 8 秒超时 → 4 条降级判据")
    d2.note("命中任一确定性门禁 → 直接出通道，一次模型都不调")
    d2.msg(2, 0, "TurnPlan(channel, reason) 交给调用方执行")
    d2.key("词表负责「排除」，模型负责「兜底」；planning 是默认结果，不是某条规则命中。")

    # ---------- 3. 七步状态机 + 中间件 ----------
    d3 = Diagram("3. 七步状态机：中间件怎么管住模型",
                 ["用户", "中间件 Middleware", "模型", "工具 / 状态"])
    d3.msg(0, 1, "这句话（可能只是一句「好的」）")
    d3.selfmsg(1, "is_confirm_reply + 当前步骤")
    d3.msg(1, 2, "本步提示词 + 收放后的工具表")
    d3.msg(2, 1, "回复 / 工具调用")
    d3.msg(1, 3, "执行工具（回退类先过 wants_back 闸门）")
    d3.msg(3, 1, "ToolMessage / 新状态快照")
    d3.selfmsg(3, "写 checkpoint + 长期记忆 store")
    d3.note("手动模式：没确认 = select_* 不在工具表里")
    d3.key("提示词只是告知；真正保证流程的是工具表的收放和 tool_choice 强推。")

    # ---------- 4. 三条代码直出旁路 ----------
    d4 = Diagram("4. 三条代码直出旁路：direct / weather / lookup",
                 ["用户", "分流器", "通道代码", "外部数据源"])
    d4.msg(0, 1, "「帮我查明天上海到杭州的高铁票」")
    d4.msg(1, 2, "channel=direct（交通词 + 日期，无行程词）")
    y1 = d4.selfmsg(2, "槽位检查：缺出发地 / 目的地 → 追问，最多 2 轮")
    d4.msg(2, 3, "12306 / 高德天气 / Tavily 搜索")
    y2 = d4.msg(3, 2, "结构化结果")
    d4.loop(y1, y2, "三条旁路各自独立执行")
    d4.msg(2, 0, "拼好的表 / 天气块 / 带来源的列表")
    d4.msg(2, 1, "（失败）返回 None → 重新分流，改由模型路由")
    d4.note("direct / weather / lookup 都不进状态机，也不让模型写数字")
    d4.key("数据由代码查、由代码写；模型只在「还要补一句」时出现。")

    # ---------- 5. 改需求：代码先写状态 ----------
    d5 = Diagram("5. 改需求时：代码先写状态，模型再跑一轮",
                 ["用户", "执行器 / 服务", "状态存储（checkpoint）", "Agent 模型"])
    d5.msg(0, 1, "「把第三天换成西湖」")
    d5.selfmsg(1, "detect_intent：mentions_day / named_cities")
    d5.msg(1, 2, "改状态：清掉下游字段，留一份 replan_backup")
    d5.msg(2, 1, "新快照（步骤已回退）")
    d5.msg(1, 3, "带着新状态跑本轮（提示词里已是新需求）")
    d5.msg(3, 1, "回复正文（改没改成，由代码保证）")
    d5.selfmsg(1, "提交后 checkpoint 落库")
    d5.note("改需求 / 回退 / 换交通 / 改天数：都在模型跑之前由代码写状态")
    d5.key("把「该不该改」和「改成什么」从模型手里拿走；模型只负责把改完的结果说清楚。")

    diagrams = [("01-turn-sequence", d1), ("02-intent-routing", d2),
                ("03-statemachine-middleware", d3), ("04-direct-bypass", d4),
                ("05-state-first", d5)]

    html_tpl = ('<!doctype html><html><head><meta charset="utf-8">'
                '<style>html,body{margin:0;padding:0;background:#fff}svg{display:block}</style>'
                '</head><body>%s</body></html>')

    made = []
    for name, d in diagrams:
        h, svg = d.render()
        svg_path = os.path.join(here, name + ".svg")
        html_path = os.path.join(here, name + ".html")
        png_path = os.path.join(out, name + ".png")
        with open(svg_path, "w", encoding="utf-8") as f:
            f.write(svg)
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_tpl % svg)
        made.append((name, h, html_path, png_path))

    if "--no-png" not in sys.argv:
        for name, h, html_path, png_path in made:
            url = "file:///" + html_path.replace("\\", "/")
            cmd = [EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                   "--no-first-run", "--no-default-browser-check",
                   "--force-device-scale-factor=2",
                   f"--window-size={W},{h}",
                   f"--screenshot={png_path}", url]
            print("render", name, h)
            subprocess.run(cmd, check=False, timeout=120)
    print("done")


if __name__ == "__main__":
    build()
