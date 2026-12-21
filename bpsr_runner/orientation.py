"""방향 캘리브레이션.

게임 API가 회전값(yaw)을 안 준다. 그래서 "W를 누르면 월드 좌표가 어느 쪽으로
움직이는가"를 직접 재서 forward 벡터를 역산한다. D로 같은 걸 해서 right를 얻는다.
(기존 calibration_cache.json에 들어있던 forward/right 벡터도 같은 방식의 결과물이다.)

핵심 한계: WASD는 카메라 기준이라, 마우스로 시점을 돌리면 basis가 통째로 틀어진다.
그래서 캘리브레이션 한 번으로 끝내지 않고, 이동할 때마다
"예상 방향 vs 실제 이동 방향"의 각도 오차를 재서 basis를 조금씩 돌린다(observe).
이러면 시점이 돌아가도 스스로 따라붙는다.
"""

import json
import math
import os
import time
from typing import List, Optional

from .game_api import GameSceneAPI
from .geometry import Vec2, dot, rotate, signed_angle
from .keys import Keyboard

CACHE_PATH = os.path.join(os.path.dirname(__file__), "calibration.json")

# 방향 성분이 이 값을 넘으면 해당 키를 누른다. 0.383 = 22.5도 -> 8방향 이동.
KEY_THRESHOLD = 0.383


class Orientation:
    def __init__(self, forward: Vec2, right: Vec2, quality: float = 1.0):
        self.forward = forward.normalized()
        self.right = right.normalized()
        self.quality = quality

    # --- 방향 -> 키 ---------------------------------------------------------

    def keys_for(self, world_dir: Vec2) -> List[str]:
        """월드 방향 벡터를 눌러야 할 WASD 조합으로 변환."""
        d = world_dir.normalized()
        if d.length < 1e-9:
            return []

        f = dot(d, self.forward)   # +면 앞, -면 뒤
        r = dot(d, self.right)     # +면 오른쪽, -면 왼쪽

        keys = []
        if f > KEY_THRESHOLD:
            keys.append("w")
        elif f < -KEY_THRESHOLD:
            keys.append("s")
        if r > KEY_THRESHOLD:
            keys.append("d")
        elif r < -KEY_THRESHOLD:
            keys.append("a")

        if not keys:
            # 임계값 사이에 낀 경우 -> 성분이 큰 쪽 하나만 누른다.
            keys.append(("w" if f >= 0 else "s") if abs(f) >= abs(r)
                        else ("d" if r >= 0 else "a"))
        return keys

    def expected_dir(self, keys: List[str]) -> Vec2:
        """이 키 조합을 눌렀을 때 나와야 하는 월드 방향."""
        f = ("w" in keys) - ("s" in keys)
        r = ("d" in keys) - ("a" in keys)
        return (self.forward * f + self.right * r).normalized()

    # --- 자가 보정 ----------------------------------------------------------

    def observe(self, keys: List[str], actual_move: Vec2, gain: float = 0.35) -> float:
        """실제 이동 방향을 보고 basis를 보정한다. 반환값은 각도 오차(도).

        gain은 한 번에 얼마나 따라갈지. 1.0이면 즉시 반영이라 노이즈에 휘둘리고,
        0.35 정도면 몇 스텝에 걸쳐 부드럽게 수렴한다.
        """
        expected = self.expected_dir(keys)
        if expected.length < 1e-9 or actual_move.length < 1e-9:
            return 0.0

        error = signed_angle(expected, actual_move.normalized())
        # 90도를 넘는 오차는 벽에 막혀 미끄러진 것일 가능성이 크다. 반영하지 않는다.
        if abs(error) > math.radians(90):
            return math.degrees(error)

        self.forward = rotate(self.forward, error * gain).normalized()
        self.right = rotate(self.right, error * gain).normalized()
        return math.degrees(error)

    # --- 저장/로드 ----------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "forward_vector": {"x": self.forward.x, "z": self.forward.z},
            "right_vector": {"x": self.right.x, "z": self.right.z},
            "quality": self.quality,
            "timestamp": time.time(),
        }

    def save(self, path: str = CACHE_PATH) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load(cls, path: str = CACHE_PATH) -> Optional["Orientation"]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            fv, rv = d["forward_vector"], d["right_vector"]
            return cls(Vec2(fv["x"], fv["z"]), Vec2(rv["x"], rv["z"]),
                       float(d.get("quality", 0.0)))
        except Exception:
            return None

    def __repr__(self) -> str:
        heading = math.degrees(math.atan2(self.forward.x, self.forward.z))
        return (f"<Orientation forward=({self.forward.x:.3f}, {self.forward.z:.3f}) "
                f"heading={heading:.1f}° quality={self.quality:.2f}>")


class CalibrationError(RuntimeError):
    pass


def wait_until_movable(api: GameSceneAPI, kb: Keyboard, timeout: float = 30.0,
                       tap: float = 0.35, min_move: float = 0.3,
                       log=print, should_stop=lambda: False) -> bool:
    """캐릭터가 실제로 움직이기 시작할 때까지 기다린다.

    던전 시작 카운트다운이나 컷신 동안에는 키 입력이 통째로 씹힌다. 그 상태에서
    캘리브레이션을 돌리면 '이동 거리 0'을 보고 벽에 막혔다고 오판한다.
    짧게 W를 눌러보며 좌표가 변하는지 확인한다.
    """
    deadline = time.time() + timeout
    attempt = 0
    while time.time() < deadline:
        if should_stop():
            log("[대기] 중지 요청으로 중단")
            return False
        attempt += 1
        start = api.position()
        if start is None:
            time.sleep(0.5)
            continue
        kb.hold_for(["w"], tap)
        time.sleep(0.25)
        end = api.position()
        if end is not None and (end.xz - start.xz).length >= min_move:
            log(f"[대기] 조작 가능 확인 ({attempt}번째 시도)")
            return True
        if attempt % 4 == 0:
            log(f"[대기] 아직 움직이지 않습니다... "
                f"({int(deadline - time.time())}초 남음)")
        time.sleep(0.6)
    log("[대기] 시간 안에 움직이지 못했습니다.")
    return False


def calibrate(api: GameSceneAPI, kb: Keyboard, hold: float = 0.7,
              settle: float = 0.35, min_move: float = 0.5,
              log=print) -> Orientation:
    """W와 D를 눌러보고 실제 이동량으로 forward/right를 측정한다.

    캐릭터가 벽에 붙어 있으면 실패한다. 트인 곳에서 돌려야 한다.
    """

    def probe(key: str) -> Vec2:
        start = api.wait_for_position(timeout=5.0)
        if start is None:
            raise CalibrationError("좌표를 읽을 수 없습니다. API와 게임 접속 상태를 확인하세요.")
        kb.hold_for([key], hold)
        time.sleep(settle)
        end = api.position()
        if end is None:
            raise CalibrationError("이동 후 좌표를 읽을 수 없습니다.")
        move = end.xz - start.xz
        if move.length < min_move:
            raise CalibrationError(
                f"'{key}' 키로 움직인 거리가 {move.length:.2f}뿐입니다. "
                "벽에 막혔거나 게임 창이 비활성 상태입니다.\n"
                "  → 트인 곳에서, 게임 창을 활성화한 상태로 다시 시도하세요."
            )
        return move.normalized()

    log("[캘리브레이션] W키 전진 측정 중...")
    forward = probe("w")
    log(f"  forward = ({forward.x:.4f}, {forward.z:.4f})")

    log("[캘리브레이션] D키 우측 이동 측정 중...")
    right = probe("d")
    log(f"  right   = ({right.x:.4f}, {right.z:.4f})")

    # forward와 right는 직교해야 한다. 내적이 0에서 멀수록 측정이 나쁘다.
    skew = abs(dot(forward, right))
    quality = max(0.0, 1.0 - skew)
    log(f"  직교성 오차 {skew:.4f} -> quality {quality:.3f}")
    if quality < 0.7:
        raise CalibrationError(
            f"측정 품질이 낮습니다 (quality={quality:.2f}). "
            "이동 중 벽에 부딪혔을 가능성이 큽니다. 트인 곳에서 다시 시도하세요."
        )

    orient = Orientation(forward, right, quality)
    log(f"[캘리브레이션] 완료 {orient}")
    return orient
