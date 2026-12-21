"""봇 불러오기 - 그 자리에서 2단 점프 -> 부유(Q).

게임의 동행 봇(파티 봇)은 내가 부유 상태가 되면 그 자리로 불려 온다 (사용자 설명, 2026-12-01).
녹화 중 패널의 '봇 불러오기' 버튼(agent)과, 녹화된 'callbots' 지점(follower)이 둘 다 이걸 부른다.
키 입력 없이 게임에 직접 시킨다 (actions.flow_at = 게임 프레임에서 점프 -> 2단 점프 -> Q).
부유에 들어가면 잠깐(hold) 떠 있다가 부유를 끝내고(Q) 내려앉을 때까지 기다린다.
"""

import time
from typing import Callable

from .bridge import BridgeError, LuaError

AIR_STATES = (3, 14, 16, 17, 18)        # 점프, 낙하, 부유, 활공, 벽 타기
FLOW_STATE = 16


def call_bots(bridge, log: Callable[[str], None], stopped: Callable[[], bool] = lambda: False,
              hold: float = 1.5) -> bool:
    """2단 점프 -> 부유로 봇들을 불러온다. 부유에 들어갔으면 True."""
    try:
        st = bridge.state()
        x, z = float(st["x"]), float(st["z"])
        # 반경을 크게 줘서 '지금 이 자리'에서 바로 뛰게 한다.
        bridge.flow_at(x, z, radius=50.0, pass_radius=50.0, ttl=3.0)
    except (BridgeError, LuaError, KeyError, TypeError, ValueError) as e:
        log(f"[봇 불러오기] 시작하지 못했습니다: {e}")
        return False
    entered = False
    end = time.time() + 4.0
    while time.time() < end and not stopped():
        try:
            if bridge.actor_state() == FLOW_STATE:
                entered = True
                break
        except (BridgeError, LuaError):
            pass
        time.sleep(0.1)
    if not entered:
        try:
            bridge.jump_at_cancel()
        except (BridgeError, LuaError):
            pass
        log("[봇 불러오기] 부유 상태가 되지 않았습니다 (기력이 모자라거나 뛸 수 없는 곳)")
        return False
    log("[봇 불러오기] 부유 - 봇들을 불러옵니다 (키 입력 없음)")
    t_end = time.time() + hold
    while time.time() < t_end and not stopped():
        time.sleep(0.1)
    try:
        bridge.flow_exit()
    except (BridgeError, LuaError):
        pass
    end = time.time() + 5.0
    while time.time() < end and not stopped():
        try:
            if bridge.actor_state() not in AIR_STATES:
                break
        except (BridgeError, LuaError):
            break
        time.sleep(0.15)
    return True
