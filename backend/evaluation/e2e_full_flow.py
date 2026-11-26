"""真实端到端：表单 → 目的地 → 交通 → 住宿 → 餐饮 → 行程 → 预算

跑法（backend 目录下，后端已在 8000 运行）：
    uv run python -m evaluation.e2e_full_flow
    uv run python -m evaluation.e2e_full_flow --base http://127.0.0.1:8000

做什么：
1. 注册一个临时用户、建会话；
2. 用表单发第一条消息（目的地杭州、3 天、2 人、高铁、舒适型酒店、特色美食、预算 3000）；
3. 读 SSE：目的地推荐 → 确认 → 高铁卡片（自动选每段第一趟有票的）→ 提交
   → 住宿卡片（自动选每段第一家）→ 提交 → 等行程生成（1–4 分钟）→ 预算；
4. 打印每一步的步骤、卡片、耗时，最后校验：行程清单生成成功、回复里有预算表。

会真调模型、12306、高德，消耗学校配额；一次约 4–6 分钟。
"""
import argparse
import json
import sys
import time
import uuid

import httpx


def _show(text: str) -> None:
    print(text, flush=True)


class Turn:
    """一次 SSE 请求收集到的东西"""

    def __init__(self, label: str, elapsed: float):
        self.label = label  # 这一步叫什么
        self.elapsed = elapsed  # 耗时
        self.text = ""  # assistant 帧拼起来的全文
        self.steps: list[str] = []  # skills 帧里的步骤名
        self.cards: list[dict] = []  # skill_ui 帧
        self.itinerary: list[dict] = []  # itinerary_plans 帧
        self.done_code = None  # done 帧的 code
        self.error = ""  # error 帧

    @property
    def card(self) -> dict | None:
        return self.cards[-1] if self.cards else None


def _read_sse(response, label: str) -> Turn:
    """把一条 SSE 响应读完，收集 assistant/skills/skill_ui/itinerary/done"""
    started = time.perf_counter()
    turn = Turn(label, 0.0)
    for line in response.iter_lines():
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        role = event.get("role")
        content = event.get("content")
        if role == "assistant" and isinstance(content, str):
            turn.text += content
        elif role == "skills" and isinstance(content, dict):
            name = content.get("skill_name")
            if name and name not in turn.steps:
                turn.steps.append(name)
        elif role == "skill_ui" and isinstance(content, dict):
            turn.cards.append(content)
        elif role == "itinerary_plans" and isinstance(content, dict):
            turn.itinerary.append(content)
        elif role == "error":
            turn.error = str(content)
        elif role == "done":
            turn.done_code = event.get("code")
            break
    turn.elapsed = time.perf_counter() - started
    return turn


def _print_turn(turn: Turn) -> None:
    _show(f"\n--- {turn.label}：{turn.elapsed:.1f}s，done={turn.done_code} ---")
    if turn.steps:
        _show(f"步骤：{' → '.join(turn.steps)}")
    for card in turn.cards:
        data = card.get("data") or {}
        segs = data.get("segments") or []
        _show(f"卡片：{card.get('skill_name')}，{len(segs)} 段")
        for seg in segs:
            options = seg.get("train_list") or seg.get("hotel_list") or seg.get("brand_list") or []
            _show(f"  {seg.get('segment_id')} {seg.get('from') or seg.get('city')} → "
                  f"{seg.get('to') or seg.get('checkOutDate')}，候选 {len(options)}")
    for frame in turn.itinerary:
        _show(f"清单：{frame.get('status')} id={frame.get('id')} {frame.get('message') or ''}")
    if turn.error:
        _show(f"错误：{turn.error}")
    head = turn.text.strip().replace("\n", " | ")
    _show(f"回复：{head[:300]}")


def _train_payload(card: dict) -> dict:
    """每段选第一趟有票的（候补也算），没有就选第一趟"""
    segments = []
    for seg in card.get("data", {}).get("segments") or []:
        options = seg.get("train_list") or []
        picked = next((o for o in options if any(k in str(o.get("ticketStatus", "")) for k in ("有", "剩", "候补"))),
                      options[0] if options else None)
        if picked is None:
            raise RuntimeError(f"{seg.get('segment_id')} 没有候选，无法提交")
        segments.append({
            "segment_id": seg["segment_id"],
            "option_id": picked.get("option_id", ""),
            "trainNo": picked.get("trainNo", ""),
            "candidate_version": seg.get("candidate_version", 1),
        })
    return {"skill_name": "train_multi_segment", "segments": segments}


def _flight_payload(card: dict) -> dict:
    """每段选第一班有票的航班"""
    segments = []
    for seg in card.get("data", {}).get("segments") or []:
        options = seg.get("flight_list") or []
        picked = next((o for o in options if any(k in str(o.get("ticketStatus", "")) for k in ("有", "剩"))),
                      options[0] if options else None)
        if picked is None:
            raise RuntimeError(f"{seg.get('segment_id')} 没有航班候选")
        segments.append({
            "segment_id": seg["segment_id"],
            "option_id": picked.get("option_id", ""),
            "flight_no": picked.get("flight_no", ""),
            "candidate_version": seg.get("candidate_version", 1),
        })
    return {"skill_name": "flight_multi_segment", "segments": segments}


def _driving_payload(card: dict) -> dict:
    """自驾没有可挑的路线，每段确认一下就行"""
    segments = [{"segment_id": seg["segment_id"]}
                for seg in card.get("data", {}).get("segments") or []]
    if not segments:
        raise RuntimeError("自驾卡片没有段")
    return {"skill_name": "driving_multi_segment", "segments": segments}


def _hotel_payload(card: dict) -> dict:
    """每段选第一家门店；品牌模式选第一个品牌"""
    segments = []
    for seg in card.get("data", {}).get("segments") or []:
        mode = seg.get("mode", "hotel")
        if mode == "hotel":
            options = seg.get("hotel_list") or []
            if not options:
                raise RuntimeError(f"{seg.get('segment_id')} 没有酒店候选")
            segments.append({"segment_id": seg["segment_id"], "mode": "hotel",
                             "hotel_id": options[0].get("hotel_id", ""), "brand_id": "",
                             "candidate_version": seg.get("candidate_version", 1)})
        else:
            options = seg.get("brand_list") or []
            if not options:
                raise RuntimeError(f"{seg.get('segment_id')} 没有品牌候选")
            segments.append({"segment_id": seg["segment_id"], "mode": "brand",
                             "hotel_id": "", "brand_id": options[0].get("brand_id", ""),
                             "candidate_version": seg.get("candidate_version", 1)})
    return {"skill_name": "hotel_multi_segment", "segments": segments}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--transport", choices=("train", "flight", "driving"), default="train",
                        help="transport=走哪种交通卡片（12306/航班不可用时用 driving）")
    args = parser.parse_args()
    base = args.base.rstrip("/") + "/api/v1"
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    tag = uuid.uuid4().hex[:8]
    timeouts = httpx.Timeout(connect=10, read=600, write=30, pool=10)

    with httpx.Client(timeout=timeouts) as client:
        response = client.post(f"{base}/users/register", json={
            "username": f"e2e_{tag}", "email": f"e2e_{tag}@example.com", "password": "Test12345"})
        token = response.json()["data"]["access_token"]
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        conversation_id = client.post(f"{base}/conversations", json={"title": "E2E 全流程"},
                                      headers=headers).json()["data"]["id"]
        _show(f"会话：{conversation_id}")

        form = {
            "departure_city": "上海", "departure_date": "2026-12-05", "travel_days": 3,
            "destination": "杭州", "adult_count": 2, "children_count": 0,
            "budget_min": 2000, "budget_max": 3000,
            "transport_types": [args.transport],
            "travel_styles": ["culture"], "food_preferences": ["specialty"],
            "accommodation_types": ["comfort_hotel"], "special_needs": "",
            "auto_confirm": False, "city_stays": [],
        }
        content = {
            "train": "上海出发去杭州玩3天，2个大人，人均预算3000，坐高铁，住舒适型酒店，想吃特色美食。",
            "flight": "上海出发去杭州玩3天，2个大人，人均预算3000，坐飞机，住舒适型酒店，想吃特色美食。",
            "driving": "上海出发去杭州玩3天，2个大人，人均预算3000，自驾过去，住舒适型酒店，想吃特色美食。",
        }[args.transport]
        body = {"conversation_id": conversation_id, "content": content, "form": form}
        with client.stream("POST", f"{base}/messages", json=body, headers=headers) as resp:
            turn = _read_sse(resp, "① 表单")
        _print_turn(turn)
        total_start = time.perf_counter()

        for attempt in range(8):
            if turn.itinerary and any(f.get("status") == "success" for f in turn.itinerary):
                _show("\n行程清单已生成，流程结束")
                break
            card = turn.card
            if card is not None:
                name = card.get("skill_name")
                if name == "train_multi_segment":
                    payload = _train_payload(card)
                    _show(f"\n提交高铁：{json.dumps(payload, ensure_ascii=False)[:200]}")
                    with client.stream("POST", f"{base}/skills/train_multi_segment/submit",
                                       json={"conversation_id": conversation_id, "payload": payload},
                                       headers=headers) as resp:
                        turn = _read_sse(resp, "③ 提交高铁 → 住宿")
                elif name == "flight_multi_segment":
                    payload = _flight_payload(card)
                    _show(f"\n提交航班：{json.dumps(payload, ensure_ascii=False)[:200]}")
                    with client.stream("POST", f"{base}/skills/flight_multi_segment/submit",
                                       json={"conversation_id": conversation_id, "payload": payload},
                                       headers=headers) as resp:
                        turn = _read_sse(resp, "③ 提交航班 → 住宿")
                elif name == "driving_multi_segment":
                    payload = _driving_payload(card)
                    _show(f"\n确认自驾：{json.dumps(payload, ensure_ascii=False)[:200]}")
                    with client.stream("POST", f"{base}/skills/driving_multi_segment/submit",
                                       json={"conversation_id": conversation_id, "payload": payload},
                                       headers=headers) as resp:
                        turn = _read_sse(resp, "③ 确认自驾 → 住宿")
                elif name == "hotel_multi_segment":
                    payload = _hotel_payload(card)
                    _show(f"\n提交住宿：{json.dumps(payload, ensure_ascii=False)[:200]}")
                    with client.stream("POST", f"{base}/skills/hotel_multi_segment/submit",
                                       json={"conversation_id": conversation_id, "payload": payload},
                                       headers=headers) as resp:
                        turn = _read_sse(resp, "④ 提交住宿 → 行程")
                else:
                    _show(f"\n遇到未处理的卡片：{name}")
                    with client.stream("POST", f"{base}/messages",
                                       json={"conversation_id": conversation_id, "content": "确认，按这个安排继续。"},
                                       headers=headers) as resp:
                        turn = _read_sse(resp, f"② 确认（{name}）")
                _print_turn(turn)
                continue
            # 没有卡片：目的地确认 / 模型追问，统一回一句确认
            with client.stream("POST", f"{base}/messages",
                               json={"conversation_id": conversation_id, "content": "确认，按这个安排继续。"},
                               headers=headers) as resp:
                turn = _read_sse(resp, "② 确认/追问")
            _print_turn(turn)

        _show(f"\n总耗时（确认之后）：{time.perf_counter() - total_start:.1f}s")
        # 拉历史做最后校验
        history = client.get(f"{base}/messages", params={"conversation_id": conversation_id},
                             headers=headers).json()["data"]
        assistant_msgs = [m for m in history["messages"] if m.get("role") == "assistant"]
        last = assistant_msgs[-1] if assistant_msgs else {}
        extra = last.get("extra_info") or {}
        _show(f"最后一条助手消息：channel={extra.get('channel')}，长度={len(last.get('content') or '')}，"
              f"有清单={bool(extra.get('itinerary_plans'))}")
        trace = extra.get("trace") or []
        if trace:
            slow = sorted(trace, key=lambda item: item.get("ms", 0), reverse=True)[:6]
            _show("最慢节点：" + " ".join(f"{item.get('name')}={item.get('ms')}ms" for item in slow))
        budget_ok = any(k in (turn.text or "") for k in ("预算", "合计", "人均"))
        itinerary_ok = bool(turn.itinerary) or bool(extra.get("itinerary_plans"))
        _show(f"校验：行程清单={'OK' if itinerary_ok else '缺失'}，预算={'OK' if budget_ok else '缺失'}")
        return 0 if itinerary_ok and budget_ok else 1


if __name__ == "__main__":
    sys.exit(main())
