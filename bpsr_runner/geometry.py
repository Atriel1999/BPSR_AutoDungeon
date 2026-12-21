"""XZ 평면 2D 벡터 연산.

게임 좌표는 (x, y, z)지만 이동 판단은 전부 XZ 평면에서만 한다.
y는 높이라서 경사로/점프 때문에 거리 계산에 넣으면 오히려 방해된다.
"""

import math
from typing import NamedTuple


class Vec2(NamedTuple):
    x: float
    z: float

    def __add__(self, other: "Vec2") -> "Vec2":
        return Vec2(self.x + other.x, self.z + other.z)

    def __sub__(self, other: "Vec2") -> "Vec2":
        return Vec2(self.x - other.x, self.z - other.z)

    def __mul__(self, k: float) -> "Vec2":
        return Vec2(self.x * k, self.z * k)

    __rmul__ = __mul__

    @property
    def length(self) -> float:
        return math.hypot(self.x, self.z)

    def normalized(self) -> "Vec2":
        n = self.length
        if n < 1e-9:
            return Vec2(0.0, 0.0)
        return Vec2(self.x / n, self.z / n)




def dot(a: Vec2, b: Vec2) -> float:
    return a.x * b.x + a.z * b.z


def cross(a: Vec2, b: Vec2) -> float:
    """2D 외적 (스칼라). 부호가 회전 방향을 알려준다."""
    return a.x * b.z - a.z * b.x


def signed_angle(a: Vec2, b: Vec2) -> float:
    """a에서 b까지의 부호 있는 각도(라디안). 범위 -pi ~ pi."""
    if a.length < 1e-9 or b.length < 1e-9:
        return 0.0
    return math.atan2(cross(a, b), dot(a, b))


def rotate(v: Vec2, angle: float) -> Vec2:
    """XZ 평면에서 angle(라디안)만큼 회전."""
    c, s = math.cos(angle), math.sin(angle)
    return Vec2(v.x * c - v.z * s, v.x * s + v.z * c)


def distance(a: Vec2, b: Vec2) -> float:
    return (a - b).length
