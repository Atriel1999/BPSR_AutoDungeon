"""좌표와 적을 담는 값 형식.

좌표·적 목록은 게임 안의 플러그인에서 읽는다 (game_api.GameSceneAPI). 예전에는
StarResonanceAPIV5.exe(패킷 감청)에서도 읽었지만, 플러그인이 둘 다 주게 된 뒤로
(0.3.0) 그 길은 지웠다 (2026-11-22).
"""

from typing import NamedTuple

from .geometry import Vec2


class Position(NamedTuple):
    x: float
    y: float
    z: float

    @property
    def xz(self) -> Vec2:
        return Vec2(self.x, self.z)


class Enemy(NamedTuple):
    id: str
    hp: int
    max_hp: int
    pos: Position
    template_id: int = 0
    name: str = ""

    @property
    def alive(self) -> bool:
        return self.hp > 0
