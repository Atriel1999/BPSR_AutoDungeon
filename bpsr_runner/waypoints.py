"""웨이포인트 파일 로더.

녹화(recorder.py)가 저장하는 포맷을 읽는다:
    {"metadata": {...}, "positions": [{"waypoint_number": 1, "x":.., "y":.., "z":..}, ...]}
"""

import json
import os
from typing import List, NamedTuple

from .geometry import Vec2


class Waypoint(NamedTuple):
    number: int
    x: float
    y: float
    z: float
    # 게임 안에서 녹화한 파일에는 지점에 이것들이 붙어 있을 수 있다 (recorder.py).
    action: str = ""        # 이 지점에서 누를 키 ("f")
    warp: bool = False      # 그 키로 순간이동한다

    @property
    def xz(self) -> Vec2:
        return Vec2(self.x, self.z)


class Route(NamedTuple):
    dungeon: str
    difficulty: str
    points: List[Waypoint]
    # 게임 안에서 녹화한 파일인가. 그렇다면 F 지점과 워프 지점이 파일에 다 들어 있다.
    # 아니면(예전 방식의 파일) dungeons.py 에 번호로 적어둔 것을 쓴다.
    self_described: bool = False

    def actions(self) -> dict:
        """{지점 번호: 누를 키}"""
        return {p.number: p.action for p in self.points if p.action}

    def warps(self) -> tuple:
        return tuple(p.number for p in self.points if p.warp)

    def __len__(self) -> int:
        return len(self.points)


def load_route(path: str) -> Route:
    if not os.path.exists(path):
        raise FileNotFoundError(f"웨이포인트 파일이 없습니다: {path}")

    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    meta = data.get("metadata", {})
    points = []
    for i, p in enumerate(data.get("positions", []), start=1):
        points.append(Waypoint(
            number=int(p.get("waypoint_number", i)),
            x=float(p["x"]), y=float(p["y"]), z=float(p["z"]),
            action=str(p.get("action") or "").lower(), warp=bool(p.get("warp")),
        ))

    if not points:
        raise ValueError(f"웨이포인트가 비어 있습니다: {path}")

    return Route(
        dungeon=meta.get("dungeon", "?"),
        difficulty=meta.get("difficulty", "?"),
        points=points,
        self_described=str(meta.get("recording_type", "")).startswith("ingame"),
    )
