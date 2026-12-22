"""시즌 엘리트 상점: '빛을 되짚는 기원 공명 인장'이 다 차면 패널에서 체크한 물건을 산다.

체크 목록 (사용자, 2026-12-16): 패널의 '구매 목록' 창에서 체크한 상품만 산다. 주간 한정처럼 개수 제한이 있는
상품을 먼저 사고, 남은 인장은 체크한 '무제한' 상품(예: 재조형 결정석)에 쓴다. 무제한 상품을 하나도 체크하지
않았으면 남은 인장은 쓰지 않고 그대로 쌓아 둔다. 아직 아무것도 안 골랐으면(settings.shop_items 가 None)
아래 예전 순서대로 산다.

우선순위 (12-22): 창에서 ▲▼로 상품 순서를 바꾼다 (settings.shop_order = 상품 이름 순서). 체크한 한정 상품을
이 순서대로 먼저 사고, 남은 인장은 체크한 무제한 상품에 (역시 이 순서대로) 쓴다.
재련석은 여러 레벨(Lv.320/340/360 …)이 함께 나오면 기본으로는 가장 높은 레벨 하나만 체크한다.

(예전 설명)

인장은 최대 200개까지만 쌓이고 그 뒤로 얻는 것은 버려진다 (사용자 설명). 그래서 판과 판 사이(마을)에서
개수를 보고, 200개가 되면 시즌 상점의 '빛을 되짚는 기원 엘리트 상점'에서 산다 (사용자가 정한 순서):

  1) '이번 주 한정' 상품 - 빛의 프리즘, 빛을 되짚는 룬 합금・축광, 재련석・Lv.340, 최고급 재료,
     가든 코인 꾸러미 순서 (재련석・Lv.320 은 사지 않는다 - 사용자, 2026-12-15)
  2) 그다음 남은 인장은 전부 재조형 결정석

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
# 재련석은 Lv.320/Lv.340 두 가지가 있어서 '재련석'만 쓰면 목록에서 먼저 나온 쪽을 산다 - 레벨까지 적는다.
# (상품 이름의 가운뎃점은 '・' U+30FB, 2026-12-15 상점 목록에서 확인)
WEEKLY_ORDER = ("빛의 프리즘", "룬 합금・축광", "재련석・Lv.340", "최고급 재료", "가든 코인")
FILLER = "재조형 결정석"      # 한정 상품을 다 산 뒤 남은 인장을 쓰는 곳
LEGACY_PICKS = WEEKLY_ORDER + (FILLER,)   # 체크 목록을 아직 안 만들었을 때 사는 것 (이름 일부)


def unlimited(it: dict) -> bool:
    """개수 제한이 없는 상품 (게임이 '더 살 수 있는 개수'를 -1 로 준다)."""
    return it.get("can", 0) < 0


def buy_count(counts: Optional[dict], name: str) -> int:
    """How many of an unlimited item to buy in total (1 unless set in the window)."""
    return max(1, int((counts or {}).get(name, 1) or 1))


def left_to_buy(counts: Optional[dict], bought: Optional[dict], name: str) -> int:
    """How many are still to be bought. At 0 the item stays checked and is just passed over (user)."""
    return max(0, buy_count(counts, name) - int((bought or {}).get(name, 0) or 0))


def short_name(name: str) -> str:
    """체크 칸에 들어가게 줄인 상품 이름."""
    return (name.replace("빛을 되짚는 기원・", "").replace("빛을 되짚는 ", "")
            .replace("・선택 선물 상자", " 상자").replace("・선택 상자", " 상자"))


REFINE = "재련석"            # 레벨이 여럿인 상품: 기본으로는 가장 높은 레벨만 체크


def _level(name: str) -> int:
    import re
    m = re.search(r"Lv\.?\s*(\d+)", name)
    return int(m.group(1)) if m else 0


def _legacy_word(it: dict) -> int:
    """예전 순서(WEEKLY_ORDER)에서 몇 번째인지. 재련석은 레벨과 상관없이 '재련석' 자리. 없으면 len."""
    for k, word in enumerate(WEEKLY_ORDER):
        if word in it["name"] or (word.startswith(REFINE) and REFINE in it["name"]):
            return k
    return len(WEEKLY_ORDER) + (0 if FILLER in it["name"] else 1)


def default_picks(items: List[dict]) -> List[str]:
    """아직 안 골랐을 때 체크해 둘 상품: 예전 순서의 상품들. 재련석은 가장 높은 레벨 하나만."""
    out = []
    refine = [x for x in items if REFINE in x["name"]]
    best = max(refine, key=lambda x: _level(x["name"]))["name"] if refine else None
    for word in LEGACY_PICKS:
        if word.startswith(REFINE):
            if best and best not in out:
                out.append(best)
            continue
        it = next((x for x in items if word in x["name"]), None)
        if it is not None and it["name"] not in out:
            out.append(it["name"])
    return out


def ordered(items: List[dict], order: Optional[List[str]] = None) -> List[dict]:
    """우선순위 순서 (창에서 ▲▼로 정한 것). 순서에 없는 상품은 뒤에, 예전 순서 → 상점 순서로."""
    pos = {name: i for i, name in enumerate(order or [])}
    idx = {id(it): i for i, it in enumerate(items)}
    return sorted(items, key=lambda it: (pos.get(it["name"], 10_000), _legacy_word(it), idx[id(it)]))


def picked(items: List[dict], picks: Optional[List[str]], order: Optional[List[str]] = None) -> List[dict]:
    """체크한 상품을 우선순위 순서로. picks 가 None 이면 기본 체크(default_picks)."""
    want = set(default_picks(items) if picks is None else picks)
    return [it for it in ordered(items, order) if it["name"] in want]


def plan_picks(items: List[dict], have: int, picks: Optional[List[str]],
               order: Optional[List[str]] = None, counts: Optional[dict] = None,
               bought: Optional[dict] = None) -> List[dict]:
    """체크한 것 중 (우선순위 순서로): 제한 있는 상품을 먼저 살 수 있는 만큼, 남은 인장은 무제한 상품에.
    무제한이 없으면 남긴다. 무제한 상품은 정한 개수(counts, 기본 1개)까지만 사고 넘어간다 (bought = 이미 산 개수)."""
    chosen = picked(items, picks, order)
    out = []
    left = have
    for it in chosen:
        if unlimited(it) or it["can"] <= 0 or it["cost"] <= 0:
            continue
        n = min(it["can"], left // it["cost"])
        if n > 0:
            out.append(dict(it, num=n))
            left -= n * it["cost"]
    for it in chosen:
        if not unlimited(it) or it["cost"] <= 0:
            continue
        n = left // it["cost"]
        n = min(n, left_to_buy(counts, bought, it["name"]))
        if n > 0:
            out.append(dict(it, num=n))
            left -= n * it["cost"]
    return out


def fetch_items(bridge, stopped: Callable[[], bool] = lambda: False, wait: float = 8.0) -> Optional[List[dict]]:
    """인장으로 사는 상점 상품 목록을 게임에서 받는다 (못 받으면 None)."""
    bridge.season_shop_fetch()
    deadline = time.time() + wait
    while time.time() < deadline and not stopped():
        time.sleep(0.4)
        items = bridge.season_shop_list(SEAL_ITEM)
        if items is not None:
            return items
    return None


def spend_seals(bridge, log: Callable[[str], None], stopped: Callable[[], bool],
                settings, threshold: int = SEAL_CAP) -> Optional[int]:
    """인장이 threshold 이상이면 체크한 상품을 산다 (plan_picks). 산 뒤 남은 인장 수 (안 샀으면 None)."""
    try:
        have = bridge.item_count(SEAL_ITEM)
    except (BridgeError, LuaError):
        return None
    if have < 0:
        return None
    if have < threshold:
        log(f"[상점] 공명 인장 {have}/{SEAL_CAP} - {threshold}개가 되면 엘리트 상점에서 삽니다")
        return None
    log(f"[상점] 공명 인장이 {have}개입니다 - 구매 목록에 체크한 상품을 삽니다 (키/클릭 없음)")
    try:
        items = fetch_items(bridge, stopped)
    except (BridgeError, LuaError) as e:
        log(f"[상점] 상점 목록을 못 받았습니다: {e}")
        return None
    if not items:
        log("[상점] 인장으로 살 수 있는 상품을 못 찾았습니다")
        return None
    picks, order = settings.shop_items, settings.shop_order
    todo = plan_picks(items, have, picks, order, settings.shop_counts, settings.shop_bought)
    if not todo:
        chosen = picked(items, picks, order)
        if not chosen:
            log("[상점] 구매 목록에 체크한 상품이 없습니다 - 인장을 그대로 둡니다")
        elif not any(unlimited(it) for it in chosen):
            log("[상점] 체크한 한정 상품은 이번 주에 다 샀고 무제한 상품은 체크하지 않았습니다 - 인장을 그대로 둡니다")
        else:
            log("[상점] 살 것이 없습니다 (정한 개수를 다 샀거나 인장이 모자랍니다)")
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
            if unlimited(it):
                n = min(it["num"], (before - have) // it["cost"]) + int(settings.shop_bought.get(it["name"], 0) or 0)
                settings.shop_bought = dict(settings.shop_bought, **{it["name"]: n})
                settings.save()
        else:
            log(f"[상점] {it['name']} {it['num']}개를 샀는데 인장이 그대로입니다 ({before}) - 여기서 멈춥니다")
            return have
    log(f"[상점] 끝 - 남은 인장 {have}")
    return have
