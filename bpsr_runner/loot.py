"""Wanted equipment for the dungeon queue: "stop when luck > crit [극] ring drops".

A target is {"part": 207 or 0 (any), "main": 1113 or 0, "sub": 1111 or 0, "best": bool, "cls": class id}.
main is the higher option and sub the lower one; best means only [극] items count.
What a dungeon can give (bridge.dungeon_loot) is read from the game's reward tables for the current class,
so options that never appear on a part are not offered.
"""
from typing import List, Optional

PARTS = {200: "무기", 201: "투구", 202: "갑옷", 203: "장갑", 204: "신발", 205: "귀걸이", 206: "목걸이",
         207: "반지", 208: "팔찌(왼쪽)", 209: "팔찌(오른쪽)", 210: "탈리스만"}
OPTIONS = {1111: "치명타", 1112: "속공", 1113: "행운", 1114: "숙련", 1115: "만능"}
ANY = "상관없음"


def matches(item: dict, target: dict) -> bool:
    """item: one value of bridge.bag_equips()."""
    if target.get("best") and not item["best"]:
        return False
    return all(not target.get(k) or item[k] == target[k] for k in ("part", "main", "sub"))


def possible(rows: List[tuple], target: dict) -> List[tuple]:
    """The (part, best, main, sub) rows a target accepts."""
    return [r for r in rows if matches(dict(zip(("part", "best", "main", "sub"), r)), target)]


def choices(rows: List[tuple], target: dict, field: str) -> List[int]:
    """Values selectable for part / main / sub given the fields chosen above it. 0 (any) comes first."""
    order = ("part", "main", "sub")
    above = {k: target.get(k) for k in order[:order.index(field)]}
    above["best"] = target.get("best")
    col = {"part": 0, "main": 2, "sub": 3}[field]
    return [0] + sorted({r[col] for r in possible(rows, above)})


def text(target: Optional[dict]) -> str:
    if not target:
        return ""
    main, sub = OPTIONS.get(target.get("main")), OPTIONS.get(target.get("sub"))
    if main and sub:
        opt = f"{main}>{sub}"
    elif main:
        opt = f"{main} 높음"
    elif sub:
        opt = f"{sub} 낮음"
    else:
        opt = "아무 옵션"
    return ("[극] " if target.get("best") else "") + PARTS.get(target.get("part"), "아무 부위") + " " + opt


def item_text(item: dict) -> str:
    return f"{item['name']} ({OPTIONS.get(item['main'], '?')}>{OPTIONS.get(item['sub'], '?')})"
