"""이매진 조각 회수하기 - 검은 안개 요새의 노란 공 먹기 이벤트.

떠 있는 바위에서 F('이벤트 활성화')를 누르면 허식 틈새 공중에 노란 공(장면 개체 133102)이 30개쯤 나온다.
제한 시간(약 45초) 안에 최대한 많이 먹는다. 먹은 개수는 던전 변수 eatball (목표 eatball_max 15, 퀘스트는 22개 단계도 있다).

이 공간에서는 점프를 누르고 있으면 천천히 떠오르고, 떼면 떨어진다 (사용자 설명, 2026-12-23 실측: 오를 때 초당 2~4m,
떨어질 때 초당 5m 안팎). 그래서 가로는 /move 로 공 쪽으로 밀고, 세로는 점프 버튼을 누르고/떼는 것으로 맞춘다.
키 입력 없음. 끝나면 점프 버튼을 반드시 뗀다 (떼지 않으면 계속 떠오른다).
"""

import math
import time
from typing import Callable, Dict, Optional, Tuple

from .bridge import BridgeError, LuaError

BALL_ID = 133102
APPEAR_WAIT = 4.0       # F 를 누른 뒤 공이 보일 때까지 기다리는 시간
TOTAL_LIMIT = 55.0      # 이벤트 전체 상한 (게임 제한 시간 약 45초 + 여유)
PER_BALL = 4.0          # 공 하나를 이만큼 쫓아도 못 먹으면 미뤄 두고 다른 공부터 (이벤트가 약 40초라 오래 붙잡지 않는다)
TAKE_DIST = 1.2         # 이만큼 붙었는데 공이 안 없어져도 먹은 것으로 친다 (사라지지 않는 경우 대비)
EMPTY_END = 2.5         # 공이 이만큼 안 보이면 이벤트가 끝난 것으로 본다
RISE_ON = 0.4           # 공이 나보다 이만큼 높으면 점프를 누른다
RISE_OFF = -0.1         # 공이 나보다 이만큼 높지 않으면(=비슷하거나 낮으면) 뗀다

Vec3 = Tuple[float, float, float]


def _me(bridge) -> Optional[Vec3]:
    st = bridge.state()
    if not st.get("has_pos"):
        return None
    return float(st["x"]), float(st["y"]), float(st["z"])


def _balls(bridge) -> Dict[int, Vec3]:
    reply = bridge.enemies(radius=40.0, dicts="EntityDict")
    out = {}
    for e in reply.get("enemies") or []:
        if e.get("base_id") == BALL_ID and e.get("has_pos"):
            out[int(e.get("ent_id") or e.get("id") or 0)] = (float(e["x"]), float(e["y"]), float(e["z"]))
    return out


def _cost(me: Vec3, b: Vec3) -> float:
    """다음 공 고르기: 올라가는 건 느리고 내려가는 건 빠르다."""
    dy = b[1] - me[1]
    return math.hypot(b[0] - me[0], b[2] - me[2]) + (dy * 1.6 if dy > 0 else -dy * 0.5)


def _count(bridge) -> int:
    try:
        return int(bridge.dungeon_vars().get("eatball", -1))
    except (BridgeError, LuaError):
        return -1


class _Jump:
    """점프 버튼. 이 공간에는 떠 있는 땅 말고 바닥이 없다 (사용자 설명) - 떼면 계속 떨어진다.
    2026-12-23 첫 시험: 한 번 누른 채로 두니 더 안 떠올라서, 아래로 떨어진 뒤 위의 공을 못 쫓았다.
    그래서 올라가야 하는데 안 오르면 뗐다가 다시 누른다."""

    REPRESS = 0.35          # 누르고 있는데 이 시간 동안 0.15m 도 안 오르면 다시 누른다

    def __init__(self, bridge):
        self.bridge, self.held = bridge, False
        self.since, self.y0 = 0.0, 0.0

    def _send(self, on: bool) -> None:
        self.bridge.act(f"jump_button({'true' if on else 'false'})")
        self.held = on

    def rise(self, y: float) -> None:
        now = time.time()
        if not self.held:
            self._send(True)
            self.since, self.y0 = now, y
        elif y > self.y0 + 0.15:
            self.since, self.y0 = now, y            # 잘 오르고 있다
        elif now - self.since > self.REPRESS:
            self._send(False)
            time.sleep(0.05)
            self._send(True)
            self.since, self.y0 = time.time(), y

    def fall(self) -> None:
        """뗀다. 2026-12-23 두 번째 시험: 내려가다 잠깐씩 다시 누르게 했더니, 누를 때마다 크게 떠올라서
        (449, 213, -142) 공 위 23m 까지 올라가 버렸다. 그래서 떼기만 하고, 너무 내려가면 rise 가 잡는다."""
        if self.held:
            self._send(False)

    def release(self) -> None:
        for _ in range(2):
            try:
                self.bridge.act("jump_button(false)")
                break
            except (BridgeError, LuaError):
                time.sleep(0.2)
        self.held = False


FEET_BELOW = 0.6        # 캐릭터 위치는 발밑이다 - 공보다 이만큼 아래에 발을 둔다


FLOW_FAR = 4.0          # 공이 가로로 이보다 멀면 부유로 간다 (사용자: 부유로 움직이면 조금 빠르다)
FLOW_DOWN = 2.5         # 이보다 많이 내려가야 하면 부유를 눌렀다 떼서 떨어진다 (사용자: 그게 더 빠를 수 있다)
FLOW_STATE = 16


class _Flow:
    """부유. 이 공간에서 부유로 움직이면 조금 빠르고, 내려갈 때도 빠르다 (사용자 설명). 올라갈 때는 끈다."""

    def __init__(self, bridge):
        self.bridge, self.on, self.tried = bridge, False, 0.0
        self.taps = 0

    def start(self, jump: "_Jump") -> None:
        if self.on or time.time() - self.tried < 0.8:
            return
        self.tried = time.time()
        jump.fall()
        self.bridge.flow_start()
        try:
            self.on = self.bridge.actor_state() == FLOW_STATE
        except (BridgeError, LuaError):
            self.on = False

    def tap(self, jump: "_Jump") -> None:
        """부유를 눌렀다 바로 뗀다 - 이게 더 빨리 내려갈 수도 있다 (사용자 설명). 0.8초에 한 번만."""
        if time.time() - self.tried < 0.8:
            return
        self.tried = time.time()
        self.taps += 1
        jump.fall()
        self.bridge.flow_start()
        time.sleep(0.1)
        self.bridge.flow_exit()
        self.on = False

    def stop(self) -> None:
        if self.on:
            try:
                self.bridge.flow_exit()
            finally:
                self.on = False


def _steer(bridge, jump: _Jump, flow: _Flow, me: Vec3, to: Vec3, low: float = -1e9) -> None:
    """to 쪽으로 간다. low 보다 내려가면 무조건 오른다 (이 공간은 떠 있는 땅 말고 바닥이 없어서, 떨어지면
    첫 시험처럼 (431, 215, -140) 으로 되돌려져 8초쯤 버린다)."""
    bridge.move(to[0], to[2], radius=0.2, ttl=0.6)
    dy = (to[1] - FEET_BELOW) - me[1]
    far = math.hypot(to[0] - me[0], to[2] - me[2])
    if dy > RISE_ON or me[1] < low:
        flow.stop()
        jump.rise(me[1])
    elif dy < -FLOW_DOWN:
        flow.stop()
        flow.tap(jump)                              # 많이 내려가야 하면 부유를 눌렀다 떼고 떨어진다
    elif far > FLOW_FAR:
        flow.start(jump)                            # 가로로 멀면 부유로 (조금 빠르다)
    elif flow.on:
        flow.stop()                                 # 공 근처: 부유를 풀고 점프로 높이를 맞춘다
        if dy >= -0.8:
            jump.rise(me[1])
    elif dy < -0.8:
        jump.fall()                                 # 조금만 내려가면 떼기만 한다
    elif jump.held:
        jump.rise(me[1])                            # 높이가 맞으면 누른 채로 떠 있는다 (떼면 떨어진다)


def collect(bridge, log: Callable[[str], None], stopped: Callable[[], bool] = lambda: False,
            exit_to: Optional[Vec3] = None) -> int:
    """노란 공을 먹는다. 끝나면 exit_to(다음 경로 지점)까지 같은 방식으로 날아가 내려선다. 먹은 개수를 돌려준다."""
    jump = _Jump(bridge)
    flow = _Flow(bridge)
    start_n = _count(bridge)
    got = 0
    try:
        balls: Dict[int, Vec3] = {}
        end = time.time() + APPEAR_WAIT
        while time.time() < end and not stopped():
            balls = _balls(bridge)
            if balls:
                break
            time.sleep(0.3)
        if not balls:
            log("  [이매진 조각] 노란 공이 안 보여서 건너뜁니다 (F 가 안 눌렸거나 이미 한 이벤트)")
            if exit_to is not None and not stopped():
                _leave(bridge, jump, flow, exit_to, stopped, log)
            return 0
        log(f"  [이매진 조각] 노란 공 {len(balls)}개 - 점프로 오르내리며 먹습니다 (지금 {start_n}개)")
        done = set()
        skipped = set()                 # 시간 안에 못 먹어 미룬 공 - 남은 공이 없으면 다시 쫓는다
        target, since = None, 0.0
        last_seen = time.time()
        began = time.time()
        limit = time.time() + TOTAL_LIMIT
        last_note = 0.0
        while time.time() < limit and not stopped():
            me = _me(bridge)
            seen = _balls(bridge)
            balls = {k: v for k, v in seen.items() if k not in done}
            if not balls and skipped & seen.keys():
                log(f"  [이매진 조각] 미뤄 둔 공 {len(skipped & seen.keys())}개를 다시 쫓습니다")
                done -= skipped
                skipped.clear()
                balls = {k: v for k, v in seen.items() if k not in done}
            if me is None:
                time.sleep(0.2)
                continue
            if not balls:
                if time.time() - last_seen > EMPTY_END:
                    break
                bridge.stop()                   # 바닥이 없으니 떨어지지 않게 점프는 그대로 둔다
                time.sleep(0.25)
                continue
            last_seen = time.time()
            if target is not None and target not in balls:
                got += 1                    # 쫓던 공이 사라졌다 = 먹었다
                target = None
            if target is not None:
                b = balls[target]
                if math.dist(me, b) <= TAKE_DIST:
                    done.add(target)
                    target = None
                elif time.time() - since > PER_BALL:
                    log(f"  [이매진 조각] ({b[0]:.0f}, {b[1]:.0f}, {b[2]:.0f}) 공을 {PER_BALL:.0f}초 쫓아도 못 먹어서 건너뜁니다")
                    done.add(target)
                    skipped.add(target)
                    target = None
            if target is None:
                left = {k: v for k, v in balls.items() if k not in done}
                if not left:
                    continue
                target = min(left, key=lambda k: _cost(me, left[k]))
                since = time.time()
            low = min(v[1] for v in balls.values()) - 2.0
            _steer(bridge, jump, flow, me, balls[target], low)
            if time.time() - last_note > 1.5:
                last_note = time.time()
                b = balls[target]
                log(f"    나 ({me[0]:.1f}, {me[1]:.1f}, {me[2]:.1f}) -> 공 ({b[0]:.1f}, {b[1]:.1f}, {b[2]:.1f}) "
                    f"점프 {'누름' if jump.held else '뗌'}{' 부유' if flow.on else ''} / 남은 공 {len(balls)}")
            time.sleep(0.12)
        n = _count(bridge)
        log(f"  [이매진 조각] 끝 - 던전 개수 {n} (시작 {start_n}, 쫓다 사라진 공 {got}, 부유 눌렀다 떼기 {flow.taps}번, "
            f"{time.time() - began:.0f}초)")
        if exit_to is not None and not stopped():
            _leave(bridge, jump, flow, exit_to, stopped, log)
        return max(got, n - start_n if n >= 0 and start_n >= 0 else 0)
    except (BridgeError, LuaError, KeyError, TypeError, ValueError) as e:
        log(f"  [이매진 조각] 멈춤: {e}")
        return got
    finally:
        try:
            flow.stop()
        except (BridgeError, LuaError):
            pass
        jump.release()
        bridge.stop()


def _fly_to(bridge, jump: _Jump, flow: _Flow, to: Vec3, stopped: Callable[[], bool], log: Callable[[str], None],
            limit: float = 25.0) -> bool:
    """이벤트 공간에서 다음 경로 지점까지 (점프로 높이를 맞추며) 간다."""
    end = time.time() + limit
    while time.time() < end and not stopped():
        me = _me(bridge)
        if me is None:
            time.sleep(0.2)
            continue
        if math.hypot(to[0] - me[0], to[2] - me[2]) <= 1.2 and abs(to[1] - me[1]) <= 2.0:
            return True
        # 아직 멀면 목표보다 조금 높게 떠서 간다 (중간 턱에 걸리지 않게)
        far = math.hypot(to[0] - me[0], to[2] - me[2]) > 3.0
        _steer(bridge, jump, flow, me, (to[0], to[1] + (1.5 if far else 0.0), to[2]))
        time.sleep(0.12)
    log(f"  [이매진 조각] 다음 지점 ({to[0]:.0f}, {to[1]:.0f}, {to[2]:.0f}) 까지 {limit:.0f}초 안에 못 갔습니다 - 길 따라 계속합니다")
    return False


RESPAWN = (430.9, 215.0, -139.6)    # 허공으로 떨어지면 여기(지하 입구)로 옮겨진다 - 경로 119번 자리
VOID_AT = (439.0, -138.0)           # 이 위는 아래가 허공이다 (떠 있는 땅에 내려앉았으면 이쪽으로 걸어 나가 떨어진다)


def _leave(bridge, jump: _Jump, flow: _Flow, exit_to: Vec3, stopped: Callable[[], bool],
           log: Callable[[str], None]) -> bool:
    """이벤트가 끝나면 그 자리에서 그냥 바닥(허공)으로 떨어진다 - 떨어지면 지하 입구(다음 지점)로 옮겨진다
    (사용자: 입구로 억지로 나오려 하지 말고 그냥 떨어져라). 떠 있는 땅에 내려앉으면 허공 쪽으로 걸어 나간다."""
    if math.dist(exit_to, RESPAWN) > 4.0:
        return _fly_to(bridge, jump, flow, exit_to, stopped, log)
    prev, note = None, 0.0
    still_since, still_y = time.time(), None
    bridge.stop()
    end = time.time() + 12.0
    while time.time() < end and not stopped():
        me = _me(bridge)
        if me is None:
            time.sleep(0.15)
            continue
        if prev is not None and math.dist(me, prev) > 8.0:
            log(f"  [이매진 조각] 허공으로 떨어져 지하 입구 ({me[0]:.0f}, {me[1]:.0f}, {me[2]:.0f}) 로 옮겨졌습니다")
            bridge.stop()
            return True
        prev = me
        if still_y is None or abs(me[1] - still_y) > 0.3:
            still_since, still_y = time.time(), me[1]
        landed = time.time() - still_since > 0.8
        if landed:
            bridge.move(VOID_AT[0], VOID_AT[1], radius=0.2, ttl=0.6)      # 땅 위다 - 허공 쪽으로 걸어 나간다
        jump.fall()
        if me[1] > RESPAWN[1] - 5.0 and not landed:
            flow.stop()
            flow.tap(jump)                          # 부유 눌렀다 떼고 떨어진다
        if time.time() - note > 1.5:
            note = time.time()
            log(f"    나 ({me[0]:.1f}, {me[1]:.1f}, {me[2]:.1f}) -> 그 자리에서 떨어지는 중{' (땅 위라 허공 쪽으로 걸음)' if landed else ''}")
        time.sleep(0.12)
    log("  [이매진 조각] 12초 안에 안 떨어졌습니다 - 날아서 갑니다")
    return _fly_to(bridge, jump, flow, exit_to, stopped, log)
