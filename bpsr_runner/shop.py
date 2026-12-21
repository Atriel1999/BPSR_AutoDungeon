"""시즌 엘리트 상점: '빛을 되짚는 기원 공명 인장'이 다 차면 정해진 순서로 사서 0 으로 만든다.

인장은 최대 200개까지만 쌓이고 그 뒤로 얻는 것은 버려진다 (사용자 설명). 그래서 판과 판 사이(마을)에서
개수를 보고, 200개가 되면 시즌 상점의 '빛을 되짚는 기원 엘리트 상점'에서 산다 (사용자가 정한 순서):

  1) '이번 주 한정' 상품 - 빛의 프리즘, 재련석, 최고급 재료, 가든 코인 꾸러미 순서
  2) 그다음 남은 인장은 전부 재조형 결정석

이 순서는 기본값이다. 패널의 '공명 인장 구매 순서' 창에서 게임 상점 목록을 보고 순서(▲▼)와
살지 말지를 바꿀 수 있다 (settings.seal_order / seal_buy). 상품은 '이름|제한종류' 로 가리킨다.

'이번 주 한정'은 게임의 주간 구매 제한(ESeasonShopRefreshType.Week = 4)이 걸린 상품이다.
상점은 화면을 열지 않고 게임 함수로 읽고 산다 (lua/actions.lua 의 season_shop_* / shop_buy).
"""
import time
from typing import Callable, List, Optional

from .bridge import BridgeError, LuaError

SEAL_ITEM = 10021            # 빛을 되짚는 기원 공명 인장 (아이템 번호, 2026-11-22 게임 표에서 확인)
SEAL_CAP = 200               # 최대 보유량
WEEKLY = 4                   # 주간 구매 제한 = 화면의 '이번 주 한정'
# 이번 주 한정 상품 중 사는 순서 (이름에 이 말이 들어간 상품).
WEEKLY_ORDER = ("빛의 프리즘", "재련석", "최고급 재료", "가든 코인")
FILLER = "재조형 결정석"      # 한정 상품을 다 산 뒤 남은 인장을 쓰는 곳


def key(it: dict) -> str:
    """상품을 가리키는 이름 (시즌이 바뀌어도 같은 상품이면 같게): 이름|제한종류."""
    return f"{it['name']}|{it['kind']}"


def _default_rank(it: dict) -> int:
    """기본 순서: 이번 주 한정 4종(정해진 순서) → 재조형 결정석 → 나머지."""
    if it["kind"] == WEEKLY:
        for i, word in enumerate(WEEKLY_ORDER):
            if word in it["name"]:
                return i
    if FILLER in it["name"]:
        return len(WEEKLY_ORDER)
    return 100


def default_buy(it: dict) -> bool:
    """처음에 살 것으로 둘 상품: 기본 순서에 있는 것만."""
    return _default_rank(it) < 100


def ordered(items: List[dict], order: Optional[List[str]] = None) -> List[dict]:
    """정한 순서대로. 순서에 없는 상품(새로 나온 것)은 그 뒤에 기본 순서로."""
    pos = {k: i for i, k in enumerate(order or [])}
    return sorted(items, key=lambda it: (pos.get(key(it), 10_000 + _default_rank(it)), it["name"]))


def wants(it: dict, buy: Optional[List[str]] = None) -> bool:
    return key(it) in buy if buy is not None else default_buy(it)


def plan(items: List[dict], have: int, order: Optional[List[str]] = None,
         buy: Optional[List[str]] = None) -> List[dict]:
    """무엇을 몇 개 살지 (위에서부터, 인장이 남는 만큼). 각 항목은 상품 dict 에 'num' 을 붙인 것.
    개수 제한이 없는 상품은 남은 인장을 다 쓰므로, 그 아래 상품은 사지 않게 된다."""
    out = []
    left = have
    for it in ordered(items, order):
        if not wants(it, buy) or it["cost"] <= 0 or it["can"] == 0:
            continue
        n = left // it["cost"]
        if it["can"] > 0:
            n = min(n, it["can"])
        if n > 0:
            out.append(dict(it, num=n))
            left -= n * it["cost"]
    return out


def spend_seals(bridge, log: Callable[[str], None], stopped: Callable[[], bool],
                threshold: int = SEAL_CAP, settings=None) -> Optional[int]:
    """인장이 threshold 이상이면 정해진 순서로 산다. 산 뒤 남은 인장 수 (안 샀으면 None)."""
    try:
        have = bridge.item_count(SEAL_ITEM)
    except (BridgeError, LuaError):
        return None
    if have < 0:
        return None
    if have < threshold:
        log(f"[상점] 공명 인장 {have}/{SEAL_CAP} - {threshold}개가 되면 엘리트 상점에서 삽니다")
        return None
    log(f"[상점] 공명 인장이 {have}개입니다 - 엘리트 상점에서 삽니다 (키/클릭 없음)")
    try:
        bridge.season_shop_fetch()
        items = None
        deadline = time.time() + 8.0
        while items is None and time.time() < deadline and not stopped():
            time.sleep(0.4)
            items = bridge.season_shop_list(SEAL_ITEM)
    except (BridgeError, LuaError) as e:
        log(f"[상점] 상점 목록을 못 받았습니다: {e}")
        return None
    if not items:
        log("[상점] 인장으로 살 수 있는 상품을 못 찾았습니다")
        return None
    todo = plan(items, have, getattr(settings, "seal_order", None) or None, getattr(settings, "seal_buy", None))
    if not todo:
        log("[상점] 살 것이 없습니다 (구매 순서 창에서 '삼'으로 둔 상품을 이번 주에 다 샀습니다)")
        return None
    for it in todo:
        if stopped():
            break
        before = have
        want = before - it["num"] * it["cost"]
        try:
            bridge.shop_buy(it["mall"], it["num"])
            deadline = time.time() + 6.0
            while time.time() < deadline:
                time.sleep(0.4)
                have = bridge.item_count(SEAL_ITEM)
                if 0 <= have <= want:
                    break
        except (BridgeError, LuaError) as e:
            log(f"[상점] '{it['name']}' 구매 실패: {e}")
            return have
        tag = "이번 주 한정, " if it["kind"] == WEEKLY else ""
        if 0 <= have < before:
            log(f"[상점] {it['name']} {it['num']}개 샀습니다 ({tag}개당 {it['cost']}) - 인장 {before} -> {have}")
        else:
            log(f"[상점] {it['name']} {it['num']}개를 샀는데 인장이 그대로입니다 ({before}) - 여기서 멈춥니다")
            return have
    log(f"[상점] 끝 - 남은 인장 {have}")
    return have
