"""봇 실행 스레드.

봇 프로그램(agent.py)이 게임 안 패널과 주고받는 동안 막히지 않게, 한 판 한 판은 여기서
별도 스레드로 돈다. 상태 변화는 콜백으로 패널(panel.PanelApp)에 알린다.

한 회차의 흐름:
    진입 -> 캘리브레이션 -> 웨이포인트 주행 -> 완료 대기/마을 복귀
"""

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import boss_points, dungeon_ids, loot, oath, party_signal, shop
from .game_api import GameSceneAPI
from .bridge import (BridgeError, deadly_remaining, LuaError, MoveBridge, find_for_pid,
                     wait_until_walking)
from .dungeons import find
from .entry import DungeonEntry, EntryConfig, EntryError
from .follower import FollowConfig, Follower
from .geometry import Vec2
from .keys import Keyboard
from .mouse import click as mouse_click
from .orientation import (CalibrationError, Orientation, calibrate,
                          wait_until_movable)
from .settings import BotSettings
from .ui import FAILURE_NAMES, NEXT_STAGE_NAMES, all_templates
from .vision import Matcher, Screen
from . import routes
from .waypoints import Route, Waypoint, load_route
from .window import activate, find_game_window, window_pid, is_foreground

WAYPOINT_DIR = "waypoints"
# 파티로 들어왔을 때 파티원이 서약을 고를 수 있게, 들어온 뒤 이만큼은 던전 시작을 미룬다 (초).
PARTY_OATH_GRACE = 10.0
# 게임의 상호작용 버튼 "부유" (InteractBtn 100346; 상호작용 715002/100346, 동작 49 EnterAutoFlow = 자동 부유).
# 미망・거룡의 발톱 보스는 HP 30~20% 에서 무적이 되어 세 섬 중 하나로 날아가고, 그때 이 F 가 뜬다 (사용자 설명).
# 사거리가 100m 라 보스방 어디서든 뜬다.
FLOAT_BTN = 100346
AIR_STATES = (3, 14, 16, 17, 18)    # EActorState: 점프, 낙하, 부유(Flow), 활공, 벽 타기
BOSS_FLY_NEAR = 5.0                 # 부유 중 보스와 이만큼 가까워지면 스틱을 놓는다 (내려앉게)
# 부유로 올라가는 동안 섬 밑면에 막히지 않게, 섬보다 높아질 때까지는 보스(섬 가운데)에서 이만큼 떨어진 곳으로
# 비켜서 올라간다. 사람이 한 것(2026-11-21 기록): 보스 바로 밑(5m)에서 F -> 보스에서 약 14m 바깥으로 비켜
# 올라감 -> 높이 381.2 에서 더 안 올라감(섬 꼭대기 380 바로 위) -> 그 높이로 보스 쪽으로 가서 섬에 내림.
BOSS_FLY_OUT = 16.0
BOSS_FLY_ABOVE = 0.5                # 보스(섬 위에 선) 높이보다 이만큼 높아지면 섬 위로 들어간다
BOSS_FLY_MIN_RISE = 15.0            # 보스가 나보다 이만큼은 높이 있어야 '섬으로 갔다'로 보고 부유한다
# 보스전에 싸움이 안 붙으면 보스 쪽으로 간다: 보스 HP 가 이만큼 동안 안 줄었고 보스가 이보다 멀면.
# 보스가 BOSS_FAR_DIST 보다 멀면 기다릴 것 없이 BOSS_IDLE_FAR_SEC 만에 간다 - 황폐한 정원에서 보스방에
# 들어와 컷신 스킵 뒤 보스(18m)를 보고도 5초를 서 있었다 (사용자: "보스 인식 대기시간이 너무 길다").
BOSS_IDLE_SEC = 5.0
BOSS_IDLE_FAR_SEC = 1.5
BOSS_FAR_DIST = 10.0
BOSS_ENGAGE_DIST = 6.0
# 보스 옆에 붙어 있는데 보스 HP 가 이만큼 동안 안 줄면 자동전투를 다시 걸어 준다 (껐다 켜기 / 키 모드면 H).
BOSS_KICK_SEC = 15.0


@dataclass
class Stats:
    completed: int = 0          # 완료된 던전 (목표 카운트는 이것 기준)
    failed: int = 0             # 실패한 시도
    attempts: int = 0           # 총 시도 (완료 + 실패)
    consecutive_failures: int = 0
    goal: int = 0               # 목표 완료 횟수
    skipped: List[int] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0    # 봇이 끝난 시각. 끝난 뒤에는 진행 시간이 여기서 멈춘다

    @property
    def elapsed(self) -> float:
        if not self.started_at:
            return 0.0
        return (self.finished_at or time.time()) - self.started_at

    @property
    def elapsed_text(self) -> str:
        s = int(self.elapsed)
        return f"{s // 60}m {s % 60}s"



def bridge_for_window(win) -> Optional[MoveBridge]:
    """이 게임 창의 프로세스에 붙은 브리지. 없으면 None.

    클라이언트를 여러 개 띄우면 브리지도 여러 개(포트 8990, 8991, ...)다. 봇은
    화면과 키 입력을 이 창에 대고 하므로 이동 명령도 같은 클라이언트로 가야 한다.
    """
    return find_for_pid(window_pid(win.hwnd) if win is not None else None)


def party_role_of(state: dict) -> Optional[str]:
    """브리지 상태에서 파티 역할을 읽는다. "leader" / "member" / "solo", 모르면 None."""
    if state.get("in_party") is None:
        return None             # 구버전 플러그인이거나 파티 정보를 아직 못 읽었다
    if not state["in_party"]:
        return "solo"
    return "leader" if state.get("is_leader") else "member"


def probe_bridge(bridge: Optional[MoveBridge]) -> tuple:
    """브리지를 쓸 수 있는지. (가능 여부, 이유)."""
    if bridge is None:
        return False, "이 게임 창에 붙은 플러그인을 찾지 못했습니다"
    return bridge.probe()


def pick_scene_api(bridge: Optional[MoveBridge]) -> tuple:
    """좌표와 적 목록을 읽을 곳 - 이 게임 창에 붙은 플러그인. (api, 성공 여부, 메시지)."""
    if bridge is None:
        return None, False, "이 게임 창에 붙은 플러그인을 찾지 못했습니다 (게임 안 Stellar 메뉴에서 오토던전을 여세요)"
    api = GameSceneAPI(bridge)
    ok, msg = api.check()
    return api, ok, msg



class BotRunner(threading.Thread):
    def __init__(self, settings: BotSettings,
                 on_log: Callable[[str], None] = print,
                 on_status: Callable[[str], None] = lambda s: None,
                 on_stats: Callable[[Stats], None] = lambda s: None,
                 on_finished: Callable[[], None] = lambda: None):
        super().__init__(daemon=True)
        self.settings = settings
        self.on_log = on_log
        self.on_status = on_status
        self.on_stats = on_stats
        # 스레드가 끝났음을 알린다. 패널이 is_alive() 폴링에만 기대지 않게 한다.
        self.on_finished = on_finished

        # 이름 주의: threading.Thread 에 이미 내부 메서드 _stop() 이 있다.
        # self._stop 으로 두면 그걸 덮어써서, 스레드가 끝난 뒤 is_alive() 가
        # 내부에서 self._stop() 을 부르는 순간 TypeError 로 터진다.
        # 그러면 is_alive() 가 영영 정상값을 못 돌려줘 패널 버튼이 안 풀린다.
        self._stop_event = threading.Event()
        self.stats = Stats(goal=settings.goal)   # 0이면 무제한
        self.outcome = ""                   # "done" / "stopped" / "failed" once the thread has ended (queue)
        self.loot_got = ""                  # the wanted equipment that dropped (settings.loot_target)
        self._loot_seen: Optional[set] = None    # equipment uuids in the bag at the last look
        self.kb = Keyboard()
        # 이 게임 창에 붙은 브리지. run() 에서 창을 찾은 뒤 고른다 (클라이언트가
        # 여러 개면 포트가 다르다).
        self._bridge: Optional[MoveBridge] = None
        self._win = None
        self._stop_polled = 0.0
        self._party_tagged = False          # 파티 설명에 표시를 달아 뒀다 (끝날 때 지운다)
        self._skip_polled = 0.0
        self._skip_broken = False           # 스킵 호출이 오류를 내면 이번 실행에서는 그만둔다
        self._revive_polled = 0.0
        self._revive_sent_at = 0.0
        self._auto_wanted = False           # 지금 자동전투가 켜져 있어야 하는가 (봇이 켠 동안 True)
        self._auto_polled = 0.0
        self._auto_restores = 0             # 꺼진 것을 다시 켠 횟수
        self._auto_hold_since = 0.0         # 공중이라 다시 켜기를 미루기 시작한 시각 (0 = 안 미룸)
        self._flow_end_since = None         # 던전 진행 상태가 End 로 바뀐 시각
        self._auto_battle_by_key = False    # 직접 지정이 효과가 없었다 -> 이번 판 남은 동안 키로 누른다
        self._no_damage_hits = 0            # 이번 판에서 '붙어 있는데 피해 없음'이 난 횟수
        self._nav_fell_short = False        # 마지막 좌표 이동이 목표에 닿지 못하고 끝났는가
        self._warps = ()                    # 이번 경로의 워프 지점 번호들
        self._deadly_checked = 0.0          # 즉사 패턴 예고를 마지막으로 읽은 시각
        self._deadly_value = None           # 그때 읽은 '남은 시간(초)'
        self._deadly_seen = None            # 마지막으로 로그에 남긴 예고 (같은 말 반복 방지)
        self._deadly_errors = 0             # 연달아 못 읽은 횟수 (많으면 그만 읽는다)
        self._bridge_checked = 0.0          # 마지막으로 확인한 시각
        self._bridge_ok = False
        self._bridge_note = None            # 마지막으로 로그에 남긴 판정 (같은 말 반복 방지)

    # --- 제어 -------------------------------------------------------------

    def stop(self) -> None:
        self._stop_event.set()

    def stopped(self) -> bool:
        if self._stop_event.is_set():
            return True
        self._poll_ingame_stop()
        return self._stop_event.is_set()

    def _poll_ingame_stop(self) -> None:
        """게임 안 오토던전(AutoDungeon) 패널의 "봇 정지"를 봇 전체 중지로 연결한다.

        stopped() 는 루프마다 불리므로 0.5초에 한 번만 물어본다. 플러그인은 정지가
        눌린 순간부터 이동 명령을 안 받기 때문에, 이 0.5초 사이에 캐릭터가 더
        걸어가지는 않는다.
        """
        if self._bridge is None or not self._bridge_ok:
            return
        now = time.time()
        if now - self._stop_polled < 0.5:
            return
        self._stop_polled = now
        try:
            st = self._bridge.state()
            if st.get("stop_requested"):
                self._log("[중지] 게임 안 오토던전 패널에서 정지를 눌렀습니다.")
                self._stop_event.set()
                return
        except BridgeError:
            # 게임이 꺼졌거나 플러그인이 죽었다. 다음 이동 때 다시 확인하게 둔다.
            self._bridge_ok = False
            self._bridge_checked = 0.0
            return
        # 로딩 화면에서는 게임이 Lua 를 돌리지 않는다 (요청이 3초 기다리다 실패한다).
        # 그때는 스킵할 화면도 없으니 묻지 않는다.
        if st.get("in_world") and not st.get("ui_loading"):
            self._maybe_skip(now)
            self._maybe_revive(now, st)
            self._keep_auto_battle(now, st)

    def _maybe_revive(self, now: float, st: dict) -> None:
        """캐릭터가 쓰러졌을 때 '제자리 부활'이 가능하면 클릭/키 없이 바로 부활한다."""
        if now - self._revive_polled < 1.5 or now - self._revive_sent_at < 4.0:
            return
        self._revive_polled = now
        if st.get("ui_cutscene"):
            return
        b = self._actions_bridge()
        if b is None:
            return
        try:
            res = b.revive_self()
            if res:
                self._revive_sent_at = now
                rid, _, name = res.partition("|")
                label = name or "제자리 부활"
                self._log(f"[부활] {label} 요청 (id={rid}, 키 입력 없음)")
        except (BridgeError, LuaError):
            pass

    def _keep_auto_battle(self, now: float, st: dict) -> None:
        """봇이 켜 둔 자동전투가 꺼져 있으면 다시 켠다.

        게임이 전투 도중에 자동전투를 꺼버리는 일이 있다 (침식・티나 보스전에서 실제로
        봤다). 켤 때 한 번 확인하는 것으로는 그 뒤에 꺼지는 것을 못 잡으므로, 던전이
        진행 중인 동안 1초에 한 번 실제 상태를 읽어본다. 컷신 중에는 건드리지 않는다.

        누가 끄는가 (2026-11-24 황폐한 정원에서 게임 안 감시로 확인): 게임 Lua 쪽 끄기 함수
        (StopPlayerAIBattle)는 불리지 않았는데 꺼졌다 - 게임 내부(C#)가 직접 끈다. 사용자가 본 것은
        '이매진을 쓰면 풀린다'. 막을 길은 못 찾아서 빨리 다시 켜는 것으로 대응한다 (2초 -> 1초).
        """
        if not self._auto_wanted or self._auto_battle_by_key or not self.settings.auto_attack:
            return
        if now - self._auto_polled < 1.0:
            return
        self._auto_polled = now
        if st.get("dungeon_flow") != "Playing" or st.get("ui_cutscene"):
            return
        b = self._actions_bridge()
        if b is None:
            return
        try:
            if b.auto_battle_state() is False:
                # 공중(점프·낙하·부유·활공·벽 타기)이면 내린 뒤에 켠다. 거룡의 발톱 98번 F 비행에서 게임이
                # 자동전투를 끄는데, 날아가는 중에 다시 켜면 아래 몹을 치려다 비행이 끊겨 떨어질 수 있다
                # (2026-11-22 03:21:23 날아가는 중에 다시 켰고 5초 뒤 113번에서 떨어졌다). 20초 넘게 공중이면 그냥 켠다.
                state = b.actor_state()
                if state in AIR_STATES or state == 9:
                    if not self._auto_hold_since:
                        self._auto_hold_since = now
                        self._log(f"[전투] 자동전투가 꺼져 있지만 {'쓰러져 있어서' if state == 9 else '공중이라'} (상태 {state}) 나중에 켭니다")
                    if now - self._auto_hold_since < 20.0:
                        return
                self._auto_hold_since = 0.0
                b.auto_battle(True)
                self._auto_restores += 1
                if self._auto_restores <= 5 or self._auto_restores % 10 == 0:
                    self._log(f"[전투] 자동전투가 꺼져 있어서 다시 켰습니다 ({self._auto_restores}번째)")
            else:
                self._auto_hold_since = 0.0
        except (BridgeError, LuaError):
            pass

    def _maybe_skip(self, now: float) -> None:
        """스킵할 수 있는 컷신/대화가 떠 있으면 건너뛴다.

        봇의 모든 대기 루프가 stopped() 를 부르므로, 여기 얹어두면 입장 대기든
        주행 중이든 보스방이든 어디서 뜨든 1초 안에 처리된다. 화면의 '[F] 키를 길게
        눌러 스킵' 문구를 찾는 게 아니라 게임에 '스킵 가능한 화면이 있는가'를 직접 묻는다.
        """
        s = self.settings
        if not (s.skip_cutscenes and s.use_game_actions) or self._skip_broken:
            return
        if now - self._skip_polled < 1.0:
            return
        self._skip_polled = now
        try:
            name = self._bridge.skip()
        except LuaError as e:
            # 스킵 코드 자체가 오류를 낸다. 계속 해봐야 같으니 이번 실행에서는 그만둔다.
            self._skip_broken = True
            self._log(f"[스킵] 스킵 기능을 쓸 수 없습니다: {e}")
            return
        except BridgeError:
            # 응답이 늦었을 뿐이다 (화면 전환 중 등). 다음 차례에 다시 묻는다.
            # 한 번 실패했다고 꺼버리면 그 판의 컷신을 전부 놓친다 — 실제로 그랬다.
            return
        if name:
            self._cut_skip_at = time.time()
            self._log(f"[스킵] 컷신/대화를 건너뛰었습니다 ({name})")

    def _status(self, text: str) -> None:
        self.on_status(text)

    def _log(self, text: str) -> None:
        self.on_log(text)

    def _push(self) -> None:
        self.on_stats(self.stats)

    # --- 한 회차 ----------------------------------------------------------

    def _run_once(self, api: GameSceneAPI, matcher: Matcher, win, route,
                  actions: dict, dungeon=None) -> bool:
        s = self.settings

        if s.auto_enter:
            self._status("진입 중")
            entry_cfg = EntryConfig(
                solo=s.solo,
                solo_checkbox_dx=s.solo_checkbox_dx,
                master_level=s.master_level if s.difficulty == "Master" else None,
                cheerup_treat=s.cheerup_treat,
                walk_sec=dungeon.enter_walk_sec if dungeon else 3.0,
                enter_target=dungeon.enter_target if dungeon else None,
                load_wait_sec=s.load_wait_sec,
            )
            entry = DungeonEntry(
                win, matcher, self.kb, entry_cfg, log=self._log, api=api,
                navigate_to=lambda x, z: self._navigate_to(api, x, z),
            )
            if getattr(s, "seal_shop", True) and not self.stopped():
                self._spend_seals()
            if s.cheerup_treat and not self.stopped():
                self._eat_dessert(entry)
                entry.cfg.cheerup_treat = False     # 입장 단계에서 또 먹지 않게
            if self._party_role() == "member" and self._already_inside():
                # 입장 확인은 이미 받았고(member.MemberLoop) 던전 안이다. 시작만 기다리면 된다.
                self._pick_oath(api)
                self._log("[파티] 파티원입니다 - 이미 던전 안입니다. 파티장이 시작하기를 기다립니다")
                waiter = self._dungeon_start_waiter()
                entered = waiter(entry_cfg.member_start_timeout) if waiter else True
                if entered:
                    self._log("[파티] 던전 시작 확인")
                elif not self.stopped():
                    raise EntryError("파티장이 던전을 시작하지 않았습니다.")
            elif self._party_role() == "member":
                self._log("[파티] 파티원입니다 - 입장과 던전 시작은 파티장이 합니다")
                entered = entry.run_member(self.stopped, self._dungeon_start_waiter())
            else:
                how = self._enter_with_actions(entry, dungeon, api)
                if how == "done":
                    entered = True
                elif how == "failed":
                    entered = False
                elif how == "in_dungeon":
                    entered = entry.run_from_device(self.stopped)
                else:
                    entered = entry.run(self.stopped)
                    # 클릭으로 들어왔으면 이 던전의 id를 배워둔다. 다음부터는 클릭 없이 간다.
                    if entered and dungeon is not None:
                        scene = self._bridge_state().get("scene")
                        if scene and dungeon_ids.learn(dungeon.file_id, s.difficulty, scene):
                            self._log(f"[입장] 이 던전의 id를 기억했습니다 ({scene}). "
                                      "다음부터는 클릭 없이 입장합니다.")

            # 체크박스 오프셋을 탐색으로 찾았으면 저장해둔다. 다음부터는
            # 후보를 훑지 않고 한 번에 누른다.
            if entry.found_solo_dx is not None and \
                    s.solo_checkbox_dx != entry.found_solo_dx:
                s.solo_checkbox_dx = entry.found_solo_dx
                s.save()
                self._log(f"[설정] 1인/2인 체크박스 오프셋 저장 "
                          f"(dx={entry.found_solo_dx})")

            if not entered:
                return False

        if self.stopped():
            return False

        # 던전 시작 카운트다운/컷신 동안에는 이동이 먹지 않는다. 풀릴 때까지 기다린다.
        # 키로 걸을 때만 게임 창을 앞으로 가져온다. 브리지로 걸으면 창이 뒤에 있어도
        # 되므로 건드리지 않는다 (다른 일을 하면서 돌려둘 수 있게).
        bridge = self._move_bridge()
        if bridge is None:
            activate(win.hwnd)
        if bridge is not None:
            # 브리지로 걸을 때는 방향을 잴 필요가 없고, 조작 가능 여부도 키를 누르지
            # 않고 확인한다: 첫 지점으로 걷기 명령을 보내서 움직이기 시작하는지 본다.
            self._status("시작 대기")
            if not self._wait_walking(bridge, self._first_target(api, route), 40.0):
                self._log("[대기] 캐릭터가 움직이지 않습니다. 이번 회차를 실패로 처리합니다.")
                return False
            orientation = Orientation.load() or Orientation(Vec2(0.0, 1.0), Vec2(1.0, 0.0), 0.0)
        else:
            self._status("캘리브레이션")
            # 실제로 움직일 수 있게 된 뒤에 캘리브레이션해야 '이동 거리 0'으로 오판하지 않는다.
            if not wait_until_movable(api, self.kb, timeout=40.0, log=self._log,
                                      should_stop=self.stopped):
                self._log("[방향] 캐릭터가 움직이지 않습니다. 이번 회차를 실패로 처리합니다.")
                return False

            orientation = Orientation.load()
            if orientation is None:
                orientation = calibrate(api, self.kb, log=self._log)
                orientation.save()
            else:
                self._log(f"[방향] 저장된 값 사용 {orientation}")

        if self.stopped():
            return False

        # 판마다 직접 지정부터 다시 쓴다. 지난 판에서 키 모드로 바뀌었어도 이어가지 않는다 -
        # 키 모드에서는 꺼진 자동전투를 다시 켜 주는 지킴이가 못 돌아서, 보스방에서 꺼지면 그대로
        # 15분을 서 있었다 (2026-11-21 23:14~00:10 거룡의 발톱 3연속 실패).
        self._auto_battle_by_key = False
        self._no_damage_hits = 0
        # 자동공격 켜기. H는 토글이라 정확히 한 번만 눌러야 한다.
        # (같은 이유로 dungeons.py 의 waypoint_actions 에는 'h'를 넣지 않는다.)
        self._auto_battle_on("자동전투 켜기")

        self._status("주행 중")
        # 워프 지점에서는 [F] 프롬프트를 확인하고 누른 뒤 방향을 다시 잰다.
        warps = self._warps
        cfg = FollowConfig(fight_on_route=s.fight_on_route,
                           fight_radius=s.fight_radius, sprint=s.sprint)
        if dungeon and dungeon.arrive_radius:
            cfg.arrive_radius = dungeon.arrive_radius
        if dungeon and dungeon.fight_priority:
            cfg.fight_priority = tuple(dungeon.fight_priority)
        # '빛을 되짚는 영체'는 모두 같이 잡고, 떨어진 아이템(F)은 파티장만 줍는다 - 파티에서 한 명만
        # 주우면 된다 (사용자 지정).
        cfg.spirit_pick = self._party_role() != "member"
        cfg.call_bots = self._party_role() != "member"      # 봇 불러오기도 파티장(혼자일 때 포함)만
        follower = Follower(api, self.kb, orientation, route, actions,
                            config=cfg, log=self._log, warp_waypoints=warps,
                            wait_prompt=self._prompt_waiter(matcher),
                            bridge=bridge, on_no_damage=self._on_no_damage,
                            warp_goal=self._warp_goal_reader(dungeon),
                            boss_arrived=self._boss_arrived_check(dungeon, api))
        result = follower.run(self.stopped)
        follower.orientation.save()

        if result.fights:
            self._log(f"[전투] 길목에서 {result.fights}번 멈춰 처리했습니다")
        if result.skipped:
            self.stats.skipped.extend(result.skipped)
            self._log(f"[주행] 건너뛴 지점 {result.skipped}")
        if not result.completed:
            # 여기서 끝나면 보스 접근도 건너뛴다. 왜 미완주인지 남긴다.
            self._log(f"[주행] 미완주: {result.reason} "
                      f"({result.last_index + 1}번째 지점에서 중단) "
                      "- 보스 접근을 실행하지 않습니다.")
            return False

        self._log("[주행] 완주 - 보스방 도착")
        self._approach_boss(dungeon, matcher, api, win)
        return self._wait_for_clear(matcher, win, dungeon, api)

    def _boss_arrived_check(self, dungeon, api):
        """경로 끝 무렵에 '보스방에 이미 들어왔는가'를 보는 함수 (follower 가 1초마다 부른다). 못 보면 None.

        보스방 컷신은 마지막 지점에 닿기 전에 나오기도 한다 (거룡의 발톱: 258번에서 컷신, 259번은 못 닿아
        17초를 뛰고 날다 건너뜀 - 그동안 '주행 중'). 경로 끝 구간에 들어온 뒤 컷신을 건너뛰었거나 지금 컷신
        화면이면 들어온 것으로 본다.
        보스와의 거리는 쓰지 않는다 - 검은 안개 요새는 162~164번 점프 발판이 보스에서 31~35m 라, 거리로 보면
        점프 도중에 경로를 끝내고 보스 쪽으로 걸어가 떨어진다.
        처치 점수로 게임이 옮겨 주는 던전(거울 속의 심판)은 옮겨짐을 따로 본다.
        """
        if self._actions_bridge() is None or self._bridge is None or getattr(dungeon, "warp_goal", None):
            return None
        first = [0.0]

        def check() -> bool:
            now = time.time()
            if not first[0]:
                first[0] = now
            if getattr(self, "_cut_skip_at", 0.0) >= first[0] - 3.0:
                self._log("[보스] 경로 끝 무렵에 컷신이 나왔습니다 - 보스방으로 봅니다")
                return True
            try:
                st = self._bridge.state()
            except BridgeError:
                st = {}
            if st.get("ui_cutscene"):
                self._log("[보스] 경로 끝 무렵에 컷신 화면입니다 - 보스방으로 봅니다")
                return True
            return False

        return check

    def _warp_goal_reader(self, dungeon):
        """처치 점수가 다 차면 보스방으로 옮겨 주는 던전이면, (지금, 최대) 를 게임에서 읽는 함수. 아니면 None."""
        goal = getattr(dungeon, "warp_goal", None) if dungeon is not None else None
        b = self._actions_bridge()
        if not goal or b is None:
            return None
        cur_name, top_name = goal
        gauge = getattr(dungeon, "fail_gauge", None)

        def read():
            try:
                v = b.dungeon_vars()
            except (BridgeError, LuaError):
                return None
            if cur_name not in v or top_name not in v or v[top_name] <= 0:
                return None
            note = ""
            if gauge and gauge[0] in v and v.get(gauge[1], 0) > 0:
                note = f"실패 게이지 {v[gauge[0]]}/{v[gauge[1]]}"
            return v[cur_name], v[top_name], note
        return read

    def _prompt_waiter(self, matcher: Matcher):
        """[F] 말풍선(Investigate)이 뜰 때까지 기다리는 콜백을 만든다.

        워프 지점에서 프롬프트가 뜨기 전에 F를 누르면 아무 일도 안 일어난다.
        follower가 이걸로 확인한 뒤 누른다.
        """
        def wait(timeout: float) -> bool:
            # 브리지가 있으면 게임이 가진 프롬프트 목록을 직접 본다. 그림 인식과
            # 달리 창이 가려져도, 이펙트가 겹쳐도 틀리지 않는다.
            bridge = self._bridge if self._bridge_ok else None
            if bridge is not None:
                found = self._wait_interaction(bridge, timeout)
                if found is not None:
                    return found
            return matcher.wait_for("investigate", timeout=timeout,
                                    should_stop=self.stopped) is not None
        return wait

    def _wait_interaction(self, bridge: MoveBridge, timeout: float) -> Optional[bool]:
        """실행 가능한 상호작용 프롬프트가 뜰 때까지 기다린다.

        떴으면 True, 시간 안에 안 떴으면 False. 브리지로 알 수 없으면(구버전
        플러그인, Lua 오류) None — 호출한 쪽이 그림 인식으로 넘어간다.
        """
        deadline = time.time() + timeout
        while True:
            try:
                if any(i["cond"] for i in bridge.interactions()):
                    return True
            except (BridgeError, LuaError):
                return None
            if self.stopped() or time.time() >= deadline:
                return False
            time.sleep(0.15)

    def _ensure_orientation(self, api: GameSceneAPI):
        """방향 basis를 준비한다. 저장된 값이 있으면 쓰고, 없으면 측정한다."""
        orientation = Orientation.load()
        if orientation is not None:
            self._log(f"[방향] 저장된 값 사용 {orientation}")
            return orientation
        orientation = calibrate(api, self.kb, log=self._log)
        orientation.save()
        return orientation

    def _move_bridge(self) -> Optional[MoveBridge]:
        """이동에 쓸 브리지. 못 쓰는 상황이면 None (= 키 입력으로 걷는다).

        게임 안의 Stellar.BotBridge 플러그인이 이동 스틱을 직접 밀어준다. 떠 있지
        않거나 응답이 이상하면 조용히 키 입력으로 돌아간다 — 브리지가
        없다고 봇이 못 도는 일은 없어야 한다.

        확인에 0.2초쯤 걸려서 5초간은 직전 판정을 재사용한다.
        """
        if self.settings.move_backend != "auto":
            return None

        now = time.time()
        if now - self._bridge_checked > 5.0:
            self._bridge_checked = now
            if self._bridge is None:
                self._bridge = bridge_for_window(self._win)
            ok, why = probe_bridge(self._bridge)
            self._bridge_ok = ok
            note = ("[이동] 브리지 사용 - 키 입력 없이 걷습니다" if ok
                    else f"[이동] 키 입력 사용 (브리지: {why})")
            if note != self._bridge_note:
                self._bridge_note = note
                self._log(note)
        return self._bridge if self._bridge_ok else None

    def _actions_bridge(self) -> Optional[MoveBridge]:
        """게임에 직접 동작을 시킬 때 쓸 브리지. 못 쓰면 None (= 기존 클릭/키)."""
        if not self.settings.use_game_actions:
            return None
        return self._bridge if (self._bridge is not None and self._bridge_ok) else None

    def _bridge_state(self) -> dict:
        """브리지가 알려주는 게임 상태. 못 읽으면 빈 dict."""
        if self._bridge is None or not self._bridge_ok:
            return {}
        try:
            return self._bridge.state()
        except BridgeError:
            return {}

    def _wait_state(self, cond: Callable[[dict], bool], timeout: float,
                    poll: float = 0.3) -> bool:
        """게임 상태가 cond 를 만족할 때까지 기다린다. 시간 안에 안 되면 False."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.stopped():
                return False
            if cond(self._bridge_state()):
                return True
            time.sleep(poll)
        return False

    def _auto_battle_on(self, why: str) -> None:
        """자동전투를 켠다.

        H 키는 누를 때마다 뒤집히는 토글이라, 지금 상태를 모르고 누르면 켜져 있던
        것을 꺼버린다. 브리지가 있으면 '켜짐'을 직접 지정하고 실제로 켜졌는지
        다시 읽어본다. 안 켜졌거나 브리지가 없으면 키를 누른다.
        """
        s = self.settings
        if not s.auto_attack:
            return
        b = None if self._auto_battle_by_key else self._actions_bridge()
        if b is not None:
            try:
                b.auto_battle(True)
                time.sleep(0.4)     # 게임이 곧바로 되돌리는 경우를 걸러낸다
                if b.auto_battle_state():
                    self._auto_wanted = True
                    self._log(f"[전투] {why} - 켜짐 (게임에 직접 지정, 키 입력 없음)")
                    return
                self._log("[전투] 게임에 직접 켰지만 유지되지 않습니다. 키로 누릅니다.")
            except (BridgeError, LuaError) as e:
                self._log(f"[전투] 자동전투 직접 지정 실패, 키로 누릅니다: {e}")
        key = s.auto_attack_key
        self._log(f"[전투] {why} ({key.upper()})")
        self.kb.tap(key, duration=0.08)
        time.sleep(0.4)

    def _on_no_damage(self) -> None:
        """적 옆에 붙어 있는데 피해가 안 들어간다 = 자동전투가 실제로는 꺼져 있다.

        '켜짐'으로 읽히는데도 안 때리는 경우를 위한 안전장치다. 게임에 직접 지정한
        값이 실제 공격으로 이어지지 않는다는 뜻이므로, 그 값을 꺼서 상태를 확실히
        '꺼짐'으로 맞춘 뒤 H 키를 한 번 눌러 켠다. 이후로는 계속 키를 쓴다.
        (값을 안 끄고 H를 누르면, 실제로는 켜져 있던 경우 오히려 꺼버린다.)
        """
        s = self.settings
        if not s.auto_attack:
            return
        b = self._actions_bridge()
        self._no_damage_hits = getattr(self, "_no_damage_hits", 0) + 1
        if b is not None and not self._auto_battle_by_key and self._no_damage_hits < 2:
            # 처음 한 번은 직접 지정으로 껐다 켜기만 한다. 피해가 잠깐 멈추는 적(HP 29% 에서 8초 멈췄다가
            # 다시 깎인 일이 있었다)에 한 번 걸렸다고 키 모드로 넘어가면, 그 뒤로 지킴이가 꺼져서 더 위험하다.
            if self._kick_auto_battle_direct(b):
                self._log("[전투] 자동전투를 껐다 다시 켰습니다 (게임에 직접 지정, 키 입력 없음)")
                return
        if b is not None and not self._auto_battle_by_key:
            self._auto_battle_by_key = True
            try:
                b.auto_battle(False)
                time.sleep(0.3)
            except (BridgeError, LuaError):
                pass
            self._log("[전투] 직접 지정한 자동전투가 효과가 없습니다. 이번 판 남은 동안은 키로 켭니다.")
        key = s.auto_attack_key
        self._log(f"[전투] 자동전투 다시 켜기 ({key.upper()})")
        self.kb.tap(key, duration=0.08)
        time.sleep(0.4)

    def _kick_auto_battle_direct(self, b) -> bool:
        """자동전투를 게임에 직접 껐다 켠다. 켜짐으로 읽히면 True."""
        try:
            b.auto_battle(False)
            time.sleep(0.3)
            b.auto_battle(True)
            time.sleep(0.4)
            self._auto_wanted = True
            return bool(b.auto_battle_state())
        except (BridgeError, LuaError):
            return False

    def _kick_auto_battle(self, why: str) -> None:
        """싸움이 멈췄을 때 자동전투를 다시 걸어 준다. 직접 지정으로 껐다 켜고, 키 모드면 H 를 한 번 누른다."""
        if not self.settings.auto_attack:
            return
        b = None if self._auto_battle_by_key else self._actions_bridge()
        if b is not None and self._kick_auto_battle_direct(b):
            self._log(f"[전투] {why} - 자동전투를 껐다 다시 켰습니다 (키 입력 없음)")
            return
        key = self.settings.auto_attack_key
        self._log(f"[전투] {why} - 자동전투 키를 누릅니다 ({key.upper()})")
        self.kb.tap(key, duration=0.08)
        time.sleep(0.4)

    def _spend_seals(self) -> None:
        """공명 인장이 다 찼으면(200) 엘리트 상점에서 정해진 순서로 산다 (shop.py). 판 사이, 입장 전에 부른다."""
        b = self._actions_bridge()
        if b is None:
            return
        self._status("상점 확인")
        try:
            shop.spend_seals(b, self._log, self.stopped, self.settings)
        except Exception as e:          # 상점 때문에 던전을 못 도는 일은 없게 한다
            self._log(f"[상점] 건너뜁니다: {e}")

    def _look_for_loot(self) -> None:
        """Queue target: compare the bag with the last look; remember a new item that matches."""
        target = self.settings.loot_target
        if not target or self.loot_got:
            return
        bag = None
        for _ in range(5):                  # Lua does not run on a loading screen
            b = self._bridge
            try:
                bag = b.bag_equips() if b is not None else None
            except (BridgeError, LuaError):
                bag = None
            if bag or self.stopped():
                break
            time.sleep(1.0)
        if not bag:
            self._log("[예약] 가방의 장비를 읽지 못했습니다. 다음 판 뒤에 다시 봅니다.")
            return
        if self._loot_seen is not None:
            for uuid, item in bag.items():
                if uuid in self._loot_seen:
                    continue
                hit = loot.matches(item, target)
                self._log(f"[예약] 새 장비: {loot.item_text(item)}" + (" - 찾던 장비입니다!" if hit else ""))
                if hit and not self.loot_got:
                    self.loot_got = loot.item_text(item)
        self._loot_seen = set(bag)

    def _dessert_state(self) -> Optional[tuple]:
        """슈퍼 에너지 디저트의 (개수, 효과 켜짐). 게임에 물어볼 수 없으면 None."""
        b = self._actions_bridge()
        if b is None:
            return None
        try:
            return b.dessert_state()
        except (BridgeError, LuaError):
            return None

    def _eat_dessert(self, entry: DungeonEntry) -> None:
        """슈퍼 에너지 디저트를 먹고, 실제로 먹혔는지 확인한다.

        먹으면 캐릭터에 버프가 붙는다 (다음 극한 공간 클리어 보상 3배). 그 버프가 있는지를
        게임에 직접 물어서 확인한다. 이미 붙어 있으면 먹지 않는다 - 지난 판이 실패해서
        효과가 그대로 남아 있을 때 하나를 더 버리지 않기 위해서다.

        먹는 것도 게임에 직접 시킨다 (가방을 열지 않는다). 그게 안 먹으면 예전처럼
        B 키로 가방을 열어서 누른다. 어느 쪽이든 끝에 버프로 결과를 확인해서 말한다.
        """
        before = self._dessert_state()
        if before is not None:
            count, active = before
            if active:
                self._log(f"[디저트] 효과가 이미 켜져 있습니다 - 먹지 않습니다 (가방에 {count}개)")
                return
            if count == 0:
                self._log("[디저트] 가방에 슈퍼 에너지 디저트가 없습니다. 건너뜁니다.")
                return
            try:
                self._bridge.dessert_use()
                # 넉넉히 기다린다. 먹혔는데 확인이 늦었다고 가방을 열어 하나를 더 먹으면
                # 아까운 아이템을 버리게 된다. 개수가 줄었거나 버프가 붙었으면 먹힌 것이다.
                deadline = time.time() + 8.0
                while time.time() < deadline and not self.stopped():
                    time.sleep(0.4)
                    now = self._dessert_state()
                    if now is not None and (now[1] or (count > 0 and 0 <= now[0] < count)):
                        self._log(f"[디저트] 먹었습니다 - 효과 {'켜짐' if now[1] else '확인 중'} "
                                  f"(남은 {now[0]}개, 키 입력 없음)")
                        return
                self._log("[디저트] 게임에 직접 시킨 사용이 반영되지 않았습니다. 가방을 열어서 먹습니다.")
            except (BridgeError, LuaError) as e:
                self._log(f"[디저트] 직접 사용 실패, 가방을 열어서 먹습니다: {e}")

        if self.stopped():
            return
        entry.step_cheerup_treat(self.stopped)
        after = self._dessert_state()
        if after is None:
            return                      # 확인할 방법이 없다 (브리지 없음). 예전과 같다.
        if after[1]:
            self._log(f"[디저트] 먹었습니다 - 효과 켜짐 확인 (남은 {after[0]}개)")
        else:
            self._log(f"[디저트] 먹지 못했습니다 - 효과가 보이지 않습니다 (가방에 {after[0]}개). "
                      "이번 판은 디저트 없이 돕니다.")

    def _pick_oath(self, api: Optional[GameSceneAPI]) -> None:
        """설정의 서약 기둥으로 걸어가서 고른다 (던전 시작 전). 못 골라도 판은 그대로 진행한다."""
        want = (self.settings.oath or "").strip()
        b = self._actions_bridge()
        if not want or b is None or api is None or self.stopped():
            return
        if self._bridge_state().get("dungeon_flow") == "Playing":
            return                      # 이미 시작됐다 (기둥이 남아 있는지 모른다)
        self._status("서약 고르는 중")
        try:
            oath.pick(b, want, lambda x, z: self._navigate_to(api, x, z), self._log, self.stopped)
        except Exception as e:          # 서약 때문에 판을 망치지 않는다
            self._log(f"[서약] 고르는 중 오류: {e}")

    def _enter_with_actions(self, entry: DungeonEntry, dungeon, api: Optional[GameSceneAPI] = None) -> str:
        """클릭 없이 게임에 직접 입장과 던전 시작을 요청한다.

        반환값:
          "done"        던전이 시작됐다. 바로 주행하면 된다.
          "in_dungeon"  들어오긴 했는데 시작을 못 시켰다. 장치까지 걸어가서 여는
                        기존 방식으로 마무리해야 한다.
          "no"          아무것도 못 했다. 처음부터 기존 방식(포탈 -> 클릭)으로 한다.

        넘기는 값은 사람이 직접 눌렀을 때 게임이 쓴 값을 기록한 것이다. 기록이
        있는 경우(1인/2인의 노멀·하드·마스터)에만 쓰고, 나머지는 기존 방식에 맡긴다.

        마스터는 던전 id가 단계와 상관없이 하나이고, 단계는 따로 넘긴다
        (기록: 환해 암초 지대 마스터 6 = AsyncStartEnterDungeon(6565, nil, .., 1, 0, 6)).
        """
        s = self.settings
        b = self._actions_bridge()
        if b is None or dungeon is None:
            return "no"
        master_diff = 0
        if s.difficulty == "Master":
            try:
                master_diff = int(s.master_level or 0)
            except ValueError:
                master_diff = 0
            if master_diff <= 0:
                return "no"     # 단계를 모르면 직접 요청하지 않는다
        did = dungeon_ids.get(dungeon.file_id, s.difficulty)
        if did is None:
            return "no"     # 한 번 클릭으로 들어가면 id를 배운다

        # 1인/2인(Single=1)인가 3~5인(Team=2)인가 (게임 열거형 EnterDungeonSelectType).
        # 파티원이 셋 이상이면 3~5인으로 들어간다. 마스터는 1, 6 단계만 1인/2인이 있다.
        members = len(self._bridge_state().get("party") or []) or 1
        select_type = 2 if members >= 3 else 1
        if select_type == 1 and master_diff and str(master_diff) not in ("1", "6"):
            self._log(f"[입장] 마스터 {master_diff}단계는 3~5인 파티로만 들어갈 수 있습니다 "
                      f"(지금 {members}명).")
            return "no"
        if select_type == 1 and not s.solo:
            return "no"     # '1인/2인'을 끄고 쓰던 예전 설정: 기존 방식에 맡긴다

        inside = lambda st: st.get("scene") == str(did)
        try:
            if entry.cfg.cheerup_treat:
                activate(entry.window.hwnd)
                entry.step_cheerup_treat(self.stopped)
                entry.cfg.cheerup_treat = False     # 기존 방식으로 넘어가도 또 먹지 않게
                if self.stopped():
                    return "no"

            self._status("입장 요청 중")
            step = f", 마스터 {master_diff}단계" if master_diff else ""
            mode = "1인/2인" if select_type == 1 else f"3~5인, {members}명"
            self._log(f"[입장] 클릭 없이 게임에 직접 요청합니다 (던전 {did}, {mode}{step})")
            if not b.enter_dungeon(did, select_type, master_diff):
                self._log("[입장] 직접 입장 요청이 거부되었습니다.")
                return "failed"
            # 요청이 먹었으면 곧 로딩이 시작되거나 scene 이 바뀐다. 파티라면 파티원이
            # 확인을 누를 때까지 로딩이 시작되지 않으므로 그만큼 더 기다린다.
            in_party = bool(self._bridge_state().get("in_party"))
            if in_party:
                self._log("[입장] 파티원의 확인을 기다립니다 (최대 60초)")
            if not self._wait_state(lambda st: st.get("ui_loading") or inside(st),
                                    60.0 if in_party else 10.0):
                self._log("[입장] 직접 입장 요청에 반응이 없습니다.")
                return "failed"

            self._status("던전 로딩 중")
            if not self._wait_state(lambda st: inside(st) and not st.get("ui_loading")
                                    and st.get("has_pos"), 120.0):
                self._log("[입장] 던전 로딩이 끝나지 않았습니다.")
                return "in_dungeon" if inside(self._bridge_state()) else "failed"
            self._log("[입장] 던전 진입 확인")
            loaded_at = time.time()
            self._pick_oath(api)
            if members >= 2 and s.oath and not self.stopped():
                # 파티원도 각자 기둥으로 가서 고를 시간을 준다 (들어온 뒤 10초까지).
                left = PARTY_OATH_GRACE - (time.time() - loaded_at)
                if left > 0:
                    self._log(f"[서약] 파티원이 고를 시간을 {left:.0f}초 줍니다.")
                    self._status("파티원 서약 대기")
                    end = time.time() + left
                    while time.time() < end and not self.stopped():
                        time.sleep(0.3)

            self._status("던전 시작 요청 중")
            # 시작 전의 진행 상태가 무엇으로 표시되는지는 아직 확실하지 않다 (처음엔
            # Ready 를 기다렸는데 30초 동안 오지 않았다). 그래서 상태 이름에 기대지
            # 않고, 들어왔으면 잠깐 둔 뒤 시작을 요청해보고 Playing 이 되는지로 판단한다.
            time.sleep(1.5)
            flow = self._bridge_state().get("dungeon_flow")
            if flow != "Playing":
                self._log(f"[입장] 클릭 없이 던전 시작을 요청합니다 (지금 진행 상태: {flow})")
                b.start_dungeon()
                if not self._wait_state(lambda st: st.get("dungeon_flow") == "Playing", 15.0):
                    flow = self._bridge_state().get("dungeon_flow")
                    self._log(f"[입장] 시작 요청에 반응이 없습니다 (진행 상태: {flow}). "
                              "장치로 걸어가서 엽니다.")
                    return "in_dungeon"
            self._log("[입장] 던전 시작 확인")
            return "done"
        except (BridgeError, LuaError) as e:
            self._log(f"[입장] 직접 요청 실패: {e}")
            return "in_dungeon" if inside(self._bridge_state()) else "failed"

    def _dungeon_ended(self) -> Optional[bool]:
        """던전이 끝났는가를 게임의 진행 상태로 판단한다.

        끝났으면 성공 여부(True/False), 아직이면 None.

        화면의 '나가기' 버튼을 그림으로 찾는 방식은 버튼이 다른 창에 가려지거나
        타이밍이 어긋나면 놓친다. 실제로 클리어했는데 버튼을 못 보고 있다가 마을로
        돌아온 뒤 '클리어 없이 송환'이라며 실패로 센 적이 있다.
        """
        if self._actions_bridge() is None:
            return None
        st = self._bridge_state()
        flow = st.get("dungeon_flow")
        if flow == "End":
            # 결산으로 넘어가기 직전 상태다. 보통 금방 Settlement 가 되므로 기다리되,
            # 한참 그대로면 끝난 것으로 본다.
            if self._flow_end_since is None:
                self._flow_end_since = time.time()
            if time.time() - self._flow_end_since < 25.0:
                return None
        elif flow != "Settlement":
            self._flow_end_since = None
            return None
        outcome = st.get("dungeon_outcome")
        self._auto_wanted = False       # 던전이 끝났다. 마을에서 자동전투를 켜고 다니지 않는다
        self._log(f"[클리어] 던전 종료 감지 (진행 상태 {flow}, 결과 {outcome})")
        return outcome != "Failed"

    def _leave_with_actions(self, matcher: Matcher) -> bool:
        """클릭 없이 게임에 직접 나가기를 요청하고 마을 도착까지 확인한다."""
        b = self._actions_bridge()
        if b is None:
            return False
        try:
            # 결산이 서버에 반영될 시간을 조금 준다 (게임은 결산 시작 2초 뒤에 결과를 보고한다).
            if not self._countdown(5.0, "결산 대기", step=5.0):
                return False
            self._status("마을 복귀 중")
            self._log("[복귀] 클릭 없이 게임에 직접 나가기를 요청합니다")
            b.leave_dungeon()
        except (BridgeError, LuaError) as e:
            self._log(f"[복귀] 직접 나가기 실패: {e}")
            return False
        if not self._wait_town_loading():
            return False
        if self._wait_for_town(matcher, timeout=60.0):
            self._log("[복귀] 마을 도착 확인")
            return True
        return False

    def _party_role(self) -> str:
        """이번 회차의 역할. "leader" 또는 "member".

        파티장만 던전을 열 수 있다. 파티원은 파티장이 입장하면 뜨는 확인 버튼만
        누르고, 던전 안의 시작 장치도 건드리지 않는다. 파티가 아니면 혼자 여는
        것이므로 파티장과 같은 흐름이다.
        """
        forced = self.settings.party_role
        if forced in ("leader", "member"):
            return forced
        if self._bridge is None or not self._bridge_ok:
            return "leader"         # 역할을 알 방법이 없다. 기존처럼 직접 연다.
        try:
            role = party_role_of(self._bridge.state())
        except BridgeError:
            return "leader"
        return "member" if role == "member" else "leader"

    # --- 파티원 봇에게 보내는 신호 -------------------------------------------

    def _party_tag_on(self, dungeon) -> None:
        """파티장일 때: 파티 설명에 "이 던전을 오토던전으로 돌린다"는 표시를 단다.

        파티원 봇은 이 표시가 있는 판만 따라 돈다 (party_signal.py). 매 판 시작할 때
        부른다 - 이미 달려 있으면 아무것도 하지 않고, 도중에 파티가 생겼어도 다음 판부터 달린다.
        """
        b = self._actions_bridge()
        if b is None or dungeon is None:
            return
        s = self.settings
        did = dungeon_ids.get(dungeon.file_id, s.difficulty)
        if did is None:
            return                  # 아직 번호를 모르는 던전이다. 한 번 들어가면 배운다.
        try:
            level = int(s.master_level or 0) if s.difficulty == "Master" else 0
        except ValueError:
            level = 0
        try:
            leader, in_team, desc = b.team_desc()
            if not (leader and in_team):
                return
            want = party_signal.tagged(desc, did, level)
            if want == desc:
                self._party_tagged = True
                return
            b.set_team_desc(want)
            self._party_tagged = True
            self._log(f"[파티] 파티원 봇이 따라 돌 수 있게 파티 설명에 표시를 달았습니다 ({want.split()[-1]})")
        except (BridgeError, LuaError) as e:
            self._log(f"[파티] 파티 설명에 표시를 달지 못했습니다: {e}")

    def _party_tag_off(self) -> None:
        """봇이 끝날 때: 달아 둔 표시를 떼어낸다 (원래 설명만 남긴다)."""
        if not getattr(self, "_party_tagged", False) or self._bridge is None:
            return
        self._party_tagged = False
        try:
            leader, in_team, desc = self._bridge.team_desc()
            if leader and in_team and party_signal.read(desc) is not None:
                self._bridge.set_team_desc(party_signal.strip(desc))
                self._log("[파티] 파티 설명의 표시를 지웠습니다")
        except (BridgeError, LuaError):
            pass                    # 봇 프로그램이 다음에 볼 때 지운다 (agent)

    def _already_inside(self) -> bool:
        """지금 (시작 전이든 진행 중이든) 던전 안에 있는가. 모르면 False."""
        st = self._bridge_state()
        scene = st.get("scene")
        return bool(scene) and scene not in dungeon_ids.TOWN_SCENE_IDS \
            and not st.get("ui_loading") \
            and st.get("dungeon_flow") in ("Active", "Ready", "Playing")

    def _dungeon_start_waiter(self):
        """던전이 시작될 때까지 기다리는 콜백 (파티원용). 브리지가 없으면 None.

        플러그인의 던전 진행 상태가 Ready(시작 전) -> Playing(시작됨)으로 바뀌는
        것을 본다.
        """
        bridge = self._bridge if self._bridge_ok else None
        if bridge is None:
            return None

        def wait(timeout: float) -> bool:
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.stopped():
                    return False
                try:
                    if bridge.state().get("dungeon_flow") == "Playing":
                        return True
                except BridgeError:
                    pass
                time.sleep(0.5)
            return False
        return wait

    def _wait_walking(self, bridge: MoveBridge, target: Vec2, timeout: float) -> bool:
        """키를 누르지 않고 조작 가능해지기를 기다린다 (target 쪽으로 걸어보며 확인).

        브리지에 문제가 생기면 False — 호출한 쪽은 그 회차를 접거나 키 방식으로
        다시 시도한다.
        """
        try:
            return wait_until_walking(bridge, target, timeout=timeout, log=self._log,
                                      should_stop=self.stopped)
        except BridgeError as e:
            self._log(f"[브리지] {e}")
            self._bridge_ok = False
            self._bridge_checked = 0.0
            return False

    def _first_target(self, api: GameSceneAPI, route) -> Vec2:
        """주행을 시작할 때 처음 향할 지점.

        추종기는 지금 위치에서 가장 가까운 지점부터 시작한다. 그 지점 위에 이미
        서 있으면 '걸어보기'가 성립하지 않으므로 그다음 지점을 고른다.
        """
        pts = route.points
        pos = api.position() if api is not None else None
        if pos is None or len(pts) == 1:
            return pts[min(1, len(pts) - 1)].xz
        limit = len(pts)
        if self._warps and (pts[0].xz - pos.xz).length <= 20.0:
            warps = set(self._warps)
            for i, wp in enumerate(pts):
                if wp.number in warps:
                    limit = i + 1
                    break
        best = min(range(limit), key=lambda i: (pts[i].xz - pos.xz).length)
        if (pts[best].xz - pos.xz).length < 1.0 and best + 1 < limit:
            best += 1
        return pts[best].xz

    def _navigate_to(self, api: GameSceneAPI, x: float, z: float,
                     urgent: bool = False) -> bool:
        """임의의 좌표 하나로 이동한다.

        웨이포인트 추종기를 그대로 재사용한다 — 지점이 하나뿐인 경로일 뿐이다.
        방향 보정, 막힘 복구, 건너뛰기가 전부 그대로 적용된다.

        단, 길목의 적을 멈춰서 처리하는 동작은 끈다. 이 함수는 '이 자리에 서야
        한다'는 곳으로 갈 때 쓴다 (던전 입구의 장치, 보스방의 교전 지점). 보스방에서
        그게 켜져 있으면 가는 길에 있는 보스를 길목의 적으로 보고 그 앞에 멈춰 서서
        정작 가야 할 자리에는 가지 않는다 (안개 속 사냥터에서 나무로 가야 하는데
        가운데의 보스에게 붙어 있었다).

        끝까지 닿지 못하고 근처에서 포기한 경우에도 True를 돌려준다 (예전부터 그랬고,
        입구 장치처럼 근처에서 F가 먹는 경우가 있어서다). 대신 그 사실을
        self._nav_fell_short 에 남긴다. 로그에 '도착'이라고 거짓말하지 않기 위해서다.

        urgent: 늦으면 죽는 길이다 (보스의 패턴을 피해 정해진 자리로 뛸 때). 턱에
        걸렸을 때 평소처럼 2초 넘게 지켜보다가 점프하면 그동안 제자리에서 맞는다.
        안개 속 사냥터에서 실제로 그랬다: 나무 4.7 앞의 턱에 걸려 점프 두 번에 6~7초를
        쓰고 그 사이에 죽었다. 급할 때는 0.7초쯤 안 나아가면 바로 뛰고, 될 때까지 뛴다.
        """
        self._nav_fell_short = False
        bridge = self._move_bridge()
        if bridge is not None:
            # 키를 누르지 않고, 목표로 걷기 명령을 보내며 조작 가능해지기를 기다린다.
            if not self._wait_walking(bridge, Vec2(x, z), 40.0):
                return False
            orientation = Orientation.load() or Orientation(Vec2(0.0, 1.0), Vec2(1.0, 0.0), 0.0)
        else:
            if not wait_until_movable(api, self.kb, timeout=40.0, log=self._log,
                                      should_stop=self.stopped):
                return False
            orientation = self._ensure_orientation(api)
        route = Route(dungeon="_target", difficulty="",
                      points=[Waypoint(number=1, x=x, y=0.0, z=z)])
        cfg = FollowConfig(fight_on_route=False, sprint=self.settings.sprint)
        if urgent:
            cfg.stuck_steps = 2             # 브리지 기준 약 0.7초 (기본은 약 2.2초)
            cfg.max_stuck_rounds = 12       # 포기하지 않고 계속 뛴다
            cfg.log_interval = 1.0
        follower = Follower(api, self.kb, orientation, route, {},
                            config=cfg, log=self._log, bridge=bridge)
        result = follower.run(self.stopped)
        follower.orientation.save()
        self._nav_fell_short = bool(result.skipped)
        return result.completed

    def _countdown(self, seconds: float, label: str, step: float = 5.0) -> bool:
        """중지 요청을 확인하면서 기다린다. 중지되면 False.

        0.5초씩 끊어서 잔다. 그래야 중지가 바로 먹고, stopped() 에 얹혀 있는
        컷신 스킵도 대기 중에 제때 돈다. 남은 시간은 step 초마다 알린다.
        """
        end = time.time() + seconds
        next_log = seconds - step
        while True:
            if self.stopped():
                return False
            left = end - time.time()
            if left <= 0:
                return True
            if next_log > 0 and left <= next_log:
                self._log(f"      {label} {next_log:.0f}초 남음")
                next_log -= step
            time.sleep(min(0.5, left))

    def _wait_boss_cutscene(self, seconds: float) -> bool:
        """보스방 컷신을 기다린다. 중지되면 False.

        예전에는 정해 둔 시간(보통 5초)을 다 기다렸다. 그런데 컷신은 들어온 지 1초쯤에 스킵되어서
        (황폐한 정원 실측) 나머지 4초는 그냥 서 있었다. 게임 상태를 읽을 수 있으면 컷신 화면이 없고
        보스가 보이는 순간 끝낸다 - 컷신이 막 시작되기 전을 끝으로 잘못 보지 않게 처음 1.5초는 기다린다.
        못 읽으면 예전처럼 정해 둔 시간을 기다린다.
        """
        b = self._actions_bridge()
        if b is None or self._bridge is None:
            self._log(f"[보스] 컷신 대기 {seconds:.0f}초")
            return self._countdown(seconds, "컷신")
        start = time.time()
        while True:
            if self.stopped():
                return False
            waited = time.time() - start
            if waited >= seconds:
                self._log(f"[보스] 컷신 대기 {seconds:.0f}초 끝")
                return True
            if waited >= 1.5:
                try:
                    st = self._bridge.state()
                except BridgeError:
                    st = {}
                if st and not st.get("ui_cutscene") and not st.get("ui_loading") \
                        and self._boss_pos(b) is not None:
                    self._log(f"[보스] 컷신이 끝났고 보스가 보입니다 ({waited:.1f}초)")
                    return True
            time.sleep(0.25)

    def _approach_boss(self, dungeon, matcher: Matcher, api: GameSceneAPI, win) -> None:
        """컷신을 기다린 뒤, 교전이 시작될 때까지 앞으로 더 간다.

        웨이포인트는 보스방 입구까지만 찍혀 있다. 들어가면 컷신이 재생되고
        그동안 키 입력이 씹힌다. 컷신이 끝난 뒤 던전에 따라 몇 초 더 전진해야
        보스가 활성화된다 (저주받은 무덤 3초, 소리 없는 도시 5초 등).

        고정 대기만 믿지 않는다. 컷신 길이는 들쭉날쭉해서 정해둔 시간보다
        길면 W가 통째로 씹힌다. 좌표로 실제 이동을 확인하고, 안 움직였으면
        다시 시도한다.
        """
        cutscene = getattr(dungeon, "boss_cutscene_sec", 0.0)
        if cutscene:
            self._status("보스방 컷신 대기")
            if not self._wait_boss_cutscene(cutscene):
                return

        target = getattr(dungeon, "boss_target", None)
        seconds = getattr(dungeon, "boss_approach_sec", 0.0)
        if target is None and not seconds:
            return

        # 화면에서 보스 그림을 찾는 것은 게임이 화면에 보일 때만 의미가 있다. 브리지로
        # 돌리면서 게임을 뒤에 둔 경우에는 찾을 수 없으니 8초를 그냥 기다리게 된다.
        background = self._move_bridge() is not None and not is_foreground(win.hwnd)
        if dungeon.boss_image and not background:
            self._status("보스 확인 중")
            m = matcher.wait_for("boss", timeout=8.0, should_stop=self.stopped)
            if m:
                self._log(f"[보스] {dungeon.boss_image} 확인 (점수 {m.score:.3f})")
            else:
                self._log(f"[보스] {dungeon.boss_image}를 못 찾았지만 "
                          "그대로 전진합니다.")

        if self.stopped():
            return

        self._status("보스 접근 중")
        if self._move_bridge() is None:
            activate(win.hwnd)      # 키로 걸을 때만. 브리지면 창을 건드리지 않는다

        # 보스방에 워프로 들어온 던전은 시점이 통째로 바뀌어 있다. 컷신이 끝난
        # 지금 다시 재야 교전 지점으로 똑바로 걸어간다.
        if getattr(dungeon, "boss_recalibrate", False) and not self.stopped():
            self._recalibrate_boss_room(api)

        # 순서: 전진(교전 시작) -> 좌표 이동(자리 잡기).
        # 둘 다 지정할 수 있고, 하나만 있으면 그것만 실행한다.
        if seconds:
            self._boss_forward(api, dungeon, seconds)

        # 싸우다가 가야 하는 보스는 따로 처리한다: 피해가 들어가는 동안 싸우고,
        # 멈추는 순간 교전 지점으로 뛴다.
        if target is not None and getattr(dungeon, "boss_target_when_stalled", False) \
                and not self.stopped():
            self._fight_then_go(api, dungeon, target)
            return

        if target is not None and not self.stopped():
            # _navigate_to 안에서 wait_until_movable 을 거치므로 컷신이
            # 예상보다 길어도 알아서 기다린다.
            tx, tz = target
            self._log(f"[보스] 교전 지점으로 이동 (x={tx:.2f}, z={tz:.2f})")
            if self._navigate_to(api, tx, tz):
                self._log("[보스] 교전 지점 근처까지만 갔습니다 (끝까지 닿지는 못함)"
                          if self._nav_fell_short else "[보스] 교전 지점 도착")
            else:
                self._log("[보스] 교전 지점에 도달하지 못했습니다. "
                          "그대로 클리어 대기로 넘어갑니다.")

    def _recalibrate_boss_room(self, api: GameSceneAPI) -> None:
        """보스방에서 방향을 다시 재고 저장한다.

        저장까지 하는 이유: 뒤이어 부르는 _navigate_to 가 저장된 값을 읽는다.
        실패해도 진행을 막지 않는다 — 기존 basis로도 follower의 자가 보정이
        어느 정도는 따라붙는다.
        """
        if self._move_bridge() is not None:
            return      # 브리지는 실제 카메라 축을 쓴다. 잴 것이 없다.

        self._status("보스방 방향 측정")
        self._log("[방향] 보스방 워프 - 방향을 다시 잽니다")
        if not wait_until_movable(api, self.kb, timeout=30.0, log=self._log,
                                  should_stop=self.stopped):
            self._log("[방향] 아직 움직일 수 없습니다. 기존 방향으로 진행합니다.")
            return
        if self.stopped():
            return
        try:
            orientation = calibrate(api, self.kb, log=self._log)
        except Exception as e:
            self._log(f"[방향] 재측정 실패: {e}")
            self._log("[방향] 기존 방향으로 진행합니다.")
            return
        orientation.save()
        self._log(f"[방향] 보스방 기준으로 갱신 {orientation}")

    def _set_auto_battle(self, on: bool) -> bool:
        """자동전투를 켜거나 끈다 (게임에 직접 지정). 바꿨으면 True.

        브리지로 직접 지정할 수 있을 때만 한다. 키(H)는 토글이라 지금 상태를 모르고
        누르면 반대로 될 수 있어서, 이런 '잠깐 껐다 켜기'에는 쓰지 않는다.
        """
        if not self.settings.auto_attack or self._auto_battle_by_key:
            return False
        b = self._actions_bridge()
        if b is None:
            return False
        try:
            b.auto_battle(on)
            self._auto_wanted = on      # 일부러 끈 동안에는 지킴이가 다시 켜지 않게
            return True
        except (BridgeError, LuaError):
            return False

    def _deadly_left(self) -> Optional[float]:
        """보스의 즉사 패턴이 터질 때까지 남은 시간(초). 예고가 없거나 못 읽으면 None.

        게임은 보스의 즉사 패턴을 미리 알려준다 (보스 옆에 패턴 이름과 남은 시간이
        뜨는 그것이다). 피해가 멈추는 것을 보고 아는 것보다 빠르고, 언제 터지는지를
        정확히 알 수 있다. 지나간 예고(남은 시간이 음수)도 그대로 돌려준다.

        0.4초에 한 번만 실제로 읽는다. 값이 처음 보이거나 바뀌면 원본을 로그에
        남긴다 - 숫자의 뜻을 실측으로 확인하기 위해서다.
        """
        now = time.time()
        if now - self._deadly_checked < 0.4:
            if self._deadly_value is None:
                return None
            return self._deadly_value - (now - self._deadly_checked)
        self._deadly_checked = now
        self._deadly_value = None
        b = self._actions_bridge()
        if b is None or self._deadly_errors >= 5:
            return None
        try:
            server_now, entries = b.boss_cd()
            events = b.boss_events()
            self._deadly_errors = 0
        except (BridgeError, LuaError) as e:
            self._deadly_errors += 1
            if self._deadly_errors == 5:
                self._log(f"[보스] 즉사 패턴 예고를 읽지 못합니다. 피해가 멈추는 것만 봅니다: {e}")
            return None

        for ev in events[:10]:
            self._log(f"[보스] 게임 이벤트: {ev}")
        best = None
        seen = []
        for e in entries:
            left = deadly_remaining(server_now, e)
            seen.append((e.get("path"), e.get("beginTime"), e.get("duration")))
            if left is None:
                continue
            # 이미 한참 지난 것은 지난 패턴의 흔적이다. 다가오는 것 중 가장 가까운 것.
            if left > -3.0 and (best is None or left < best):
                best = left
        seen = tuple(sorted(str(x) for x in seen))
        if seen != self._deadly_seen:
            self._deadly_seen = seen
            for e in entries:
                left = deadly_remaining(server_now, e)
                raw = ", ".join(f"{k}={v}" for k, v in e.items())
                self._log("[보스] 즉사 패턴 예고: "
                          + (f"{left:.1f}초 뒤" if left is not None else "남은 시간 계산 불가")
                          + f"  ({raw})")
        self._deadly_value = best
        return best

    def _fight_then_go(self, api: GameSceneAPI, dungeon, target) -> None:
        """보스와 싸우다가, 즉사 패턴이 오기 전에 교전 지점(target)으로 간다.

        이런 보스는 싸우는 도중 무적이 되고, 얼마 뒤 정해진 자리에 없으면 죽는 공격을
        한다. 안개 속 사냥터 실측: 피해가 멈추고 10.4초 뒤에 터지고, 가운데에서
        나무까지 가는 데 5~6초가 걸린다. 그래서 '언제 출발하느냐'가 전부다.

        출발 신호는 두 가지다 (_fight_until_stalled):
          1) 게임이 알려주는 즉사 패턴 예고 - 터지는 시각을 알 수 있어서 넉넉히 먼저 간다
          2) 피해가 멈춤 - 예고를 못 읽을 때의 예비

        출발할 때 자동전투를 끈다. 켜둔 채로는 자동전투가 (무적이 된) 보스를 계속
        공격하려고 캐릭터를 붙잡아서 이동 명령이 몇 초씩 먹지 않았다. 예고를 보고
        간 경우에는 패턴이 지나갈 때까지 끈 채로 서 있다가 다시 켠다.

        한 번으로 끝나지 않을 수도 있다. 교전 지점에서 피해가 다시 들어가기 시작하면
        돌아가 싸우고, 다음 신호가 오면 또 간다.
        """
        tx, tz = target
        stall = getattr(dungeon, "boss_stall_sec", 1.5)
        for cycle in range(1, 6):
            if self.stopped():
                return
            why = self._fight_until_stalled(api, stall_sec=stall, goal=target)
            if self.stopped():
                return

            paused = self._set_auto_battle(False)
            self._log(f"[보스] 교전 지점으로 이동 (x={tx:.2f}, z={tz:.2f})"
                      + (" - 자동전투를 잠깐 끕니다" if paused else ""))
            ok = self._navigate_to(api, tx, tz, urgent=True)
            if ok:
                self._log("[보스] 교전 지점 근처까지만 갔습니다 (끝까지 닿지는 못함)"
                          if self._nav_fell_short else "[보스] 교전 지점 도착")
                if why == "deadly":
                    self._wait_deadly_out()
            if paused:
                self._set_auto_battle(True)
            if not ok:
                self._log("[보스] 교전 지점에 도달하지 못했습니다. "
                          "그대로 클리어 대기로 넘어갑니다.")
                return

            # 여기서 끝나면 좋고(대부분), 피해가 다시 들어가기 시작하면 한 번 더 돈다.
            # 무적이 풀리기까지 한참 걸린다 (실측 37초). 넉넉히 기다린다.
            if why not in ("stalled", "deadly") or not self._damage_resumes(api, 50.0):
                return
            self._log(f"[보스] 피해가 다시 들어갑니다. 계속 싸웁니다 ({cycle + 1}번째)")

    def _wait_deadly_out(self, max_wait: float = 20.0) -> None:
        """교전 지점에 선 채로 즉사 패턴이 지나가기를 기다린다 (자동전투는 꺼둔 채).

        일찍 도착했는데 자동전투를 바로 켜면, 패턴이 터지기 전에 자동전투가 보스를
        쫓아 자리를 떠날 수 있다.
        """
        started = time.time()
        told = False
        while not self.stopped() and time.time() - started < max_wait:
            left = self._deadly_left()
            if left is None or left < -1.5:
                break
            if not told:
                told = True
                self._log(f"[보스] 즉사 패턴까지 {max(left, 0.0):.1f}초 - 이 자리에서 기다립니다")
            if self._bridge_state().get("dungeon_flow") in ("Settlement", "End"):
                return
            time.sleep(0.3)
        if told:
            self._log("[보스] 즉사 패턴이 지나갔습니다")

    def _damage_resumes(self, api: GameSceneAPI, timeout: float, radius: float = 40.0) -> bool:
        """교전 지점에 선 채로 기다린다. 피해가 다시 들어가기 시작하면 True.

        던전이 끝났거나, timeout 동안 아무 변화가 없으면 False (할 일이 끝났다).
        """
        lowest = {}
        deadline = time.time() + timeout
        while time.time() < deadline and not self.stopped():
            if self._bridge_state().get("dungeon_flow") in ("Settlement", "End"):
                return False
            pos = api.position() if api is not None else None
            if pos is not None:
                try:
                    enemies = api.nearby_enemies(pos.xz, radius)
                except Exception:
                    enemies = []
                for e in enemies:
                    if e.id in lowest and e.hp < lowest[e.id]:
                        return True
                    lowest[e.id] = min(e.hp, lowest.get(e.id, e.hp))
            time.sleep(0.5)
        return False

    def _fight_until_stalled(self, api: GameSceneAPI, radius: float = 30.0,
                             stall_sec: float = 1.5, start_sec: float = 25.0,
                             max_sec: float = 300.0, goal=None) -> str:
        """보스에게 피해가 들어가는 동안은 싸우고, 피해가 멈추면 돌아온다.

        어떤 보스는 싸우는 도중 HP가 더 안 깎이는 구간이 오고, 그때 정해진 자리로
        가야 다음으로 넘어간다. 그 '때'는 HP 숫자로 정해두기보다 결과로 본다:
        한동안(stall_sec) 누구의 HP도 줄지 않으면 그때다.

        끝난 이유를 돌려준다:
          "deadly"   게임이 즉사 패턴을 예고했고, 지금 떠나야 여유 있게 닿는다 (정상)
          "stalled"  피해가 들어가다가 stall_sec 동안 멈췄다 -> 갈 때다 (예비 신호)
          "no_fight" start_sec 이 지나도록 피해가 한 번도 안 들어갔다 / 보스가 안 보인다
          "gone"     적이 다 사라졌다
          "timeout"  max_sec 이 지났다
        브리지가 있으면 보스와 벌어졌을 때 키 없이 다가간다.
        """
        self._status("보스전")
        self._log("[보스] 보스와 싸웁니다 - 피해가 멈추면 교전 지점으로 갑니다")
        bridge = self._move_bridge()
        lowest = {}                 # 적별로 지금까지 본 가장 낮은 HP
        started = time.time()
        last_damage = None          # 마지막으로 피해가 들어간 시각 (아직 없으면 None)
        last_log = 0.0
        seen_enemy = False
        why = "stopped"
        poll = 0.25                 # 멈춘 것을 빨리 알아채야 한다. 자주 본다.

        while not self.stopped():
            now = time.time()
            if now - started >= max_sec:
                self._log("[보스] 너무 오래 걸립니다. 교전 지점으로 갑니다.")
                why = "timeout"
                break
            pos = api.position() if api is not None else None
            if pos is None:
                time.sleep(poll)
                continue

            # 가장 먼저 볼 것: 게임이 알려주는 즉사 패턴 예고. 걸어갈 시간에 여유
            # 6초를 더한 것보다 적게 남았으면 지금 떠난다. 일찍 가서 잃는 것은 몇 초의
            # 공격뿐이고, 늦으면 죽는다. (걷는 속도 실측 약 5/초, 나무 앞 턱에서 느려진다)
            left = self._deadly_left()
            if left is not None and goal is not None:
                gap = (Vec2(goal[0], goal[1]) - pos.xz).length
                lead = max(8.0, gap / 4.5 + 6.0)
                if 0.0 < left <= lead:
                    self._log(f"[보스] 즉사 패턴 {left:.1f}초 전 - 교전 지점으로 갑니다 "
                              f"(거리 {gap:.1f}, 미리 떠나는 기준 {lead:.1f}초)")
                    why = "deadly"
                    break

            try:
                enemies = api.nearby_enemies(pos.xz, radius)
            except Exception:
                enemies = []

            if not enemies:
                if seen_enemy:
                    self._log("[보스] 주변에 적이 없습니다. 교전 지점으로 갑니다.")
                    why = "gone"
                    break
                if now - started >= start_sec:
                    self._log("[보스] 보스가 보이지 않습니다. 교전 지점으로 갑니다.")
                    why = "no_fight"
                    break
                time.sleep(poll)
                continue
            seen_enemy = True

            alive = {e.id for e in enemies}
            if any(i not in alive for i in lowest):
                last_damage = now                       # 보던 적이 사라졌다 = 죽였다
            for e in enemies:
                if e.id in lowest and e.hp < lowest[e.id]:
                    last_damage = now
                lowest[e.id] = min(e.hp, lowest.get(e.id, e.hp))
            lowest = {i: hp for i, hp in lowest.items() if i in alive}

            target = enemies[0]
            pct = 100.0 * target.hp / max(target.max_hp, 1)
            if last_damage is not None and now - last_damage >= stall_sec:
                self._log(f"[보스] {stall_sec:.1f}초째 피해가 안 들어갑니다 (HP {pct:.0f}%) "
                          "- 교전 지점으로 갑니다")
                why = "stalled"
                break
            if last_damage is None and now - started >= start_sec:
                self._log(f"[보스] {start_sec:.0f}초가 지나도 피해가 들어가지 않습니다. "
                          "교전 지점으로 갑니다.")
                why = "no_fight"
                break

            # 보스와 벌어졌으면 다가간다 (자동전투가 닿을 거리까지). 단, 피해가 막
            # 멈춘 참이면 쫓지 않는다 - 무적이 되어 뛰어다니는 보스를 따라가면 가야 할
            # 자리에서 멀어진다 (실제로 2초쯤 반대쪽으로 끌려갔다).
            dist = (target.pos.xz - pos.xz).length
            chasing_ok = last_damage is None or now - last_damage < 0.6
            if bridge is not None and dist > 4.0 and chasing_ok:
                try:
                    bridge.move(target.pos.x, target.pos.z, radius=3.0, ttl=0.8)
                except BridgeError:
                    bridge = None

            if now - last_log >= 5.0:
                last_log = now
                self._log(f"[보스] 전투 중... HP {pct:.0f}% / 거리 {dist:.1f}")
            time.sleep(poll)
        if bridge is not None:
            bridge.stop()
        return why

    def _boss_forward(self, api: GameSceneAPI, dungeon, seconds: float) -> None:
        """보스에게 다가가 교전을 시작한다.

        원래 방식은 W를 seconds 초 누르는 것이다. 한 번 그렇게 가보면 어디에 닿는지
        알게 되므로 그 지점을 기억해 두고, 다음부터는 (브리지가 있으면) 키를 누르지
        않고 그 좌표로 걸어간다. 좌표 이동이 안 되면 W로 돌아간다.
        """
        # 브리지가 있고 보스가 보이면: 키 없이 보스 쪽으로 seconds 초 걷는다 (게임 창이 뒤에 있어도 된다).
        if self._move_bridge() is not None and not self.stopped():
            done = self._walk_toward_boss(api, seconds)
            if done is not None:
                return
        key = (dungeon.file_id, self.settings.difficulty)
        point = boss_points.get(*key)
        if point is not None and self._move_bridge() is not None:
            x, z = point
            self._log(f"[보스] 교전 시작 지점으로 이동 (x={x:.1f}, z={z:.1f}) - 키 입력 없음")
            if self._navigate_to(api, x, z):
                self._log("[보스] 교전 시작 지점 근처까지만 갔습니다 (끝까지 닿지는 못함)"
                          if self._nav_fell_short else "[보스] 교전 시작 지점 도착")
                return
            if self.stopped():
                return
            self._log("[보스] 좌표 이동이 안 됩니다. W 전진으로 합니다.")

        end = self._forward_until_moved(api, seconds)
        # 제대로 걸어간 경우에만 기억한다. 컷신에 막혀 조금만 간 값을 적어두면
        # 다음부터 계속 모자란 곳에 선다. (달리기 속도는 초당 4 안팎이다.)
        if end is not None and end[1] >= seconds * 2.0:
            pos = end[0]
            if boss_points.learn(*key, pos.x, pos.z):
                self._log(f"[보스] 이 지점을 기억했습니다 (x={pos.x:.1f}, z={pos.z:.1f}). "
                          "다음부터는 키 없이 이 좌표로 갑니다.")

    def _walk_toward_boss(self, api: GameSceneAPI, seconds: float):
        """보스 쪽으로 seconds 초 걷는다 (브리지, 키 입력 없음). 보스가 안 보이면 None - 예전 방식으로.

        컷신이 늦게 끝나 안 움직였으면 기다렸다가 다시 한다 (W 전진과 같은 규칙). 보스 4m 앞에서 멈춘다.
        (도착 위치, 이동 거리) 를 돌려준다.
        """
        bridge = self._move_bridge()
        actions = self._actions_bridge()
        if bridge is None or actions is None:
            return None
        boss = self._boss_pos(actions)
        if boss is None:
            self._log("[보스] 보스 위치를 못 읽었습니다. 예전 방식(W 전진)으로 합니다.")
            return None
        for attempt in range(1, 4):
            if self.stopped():
                return None
            before = api.position_or_last()
            self._log(f"[보스] 교전 시작을 위해 보스 쪽으로 {seconds:.1f}초 전진 ({attempt}회차, 키 입력 없음)")
            end = time.time() + seconds
            try:
                while time.time() < end and not self.stopped():
                    boss = self._boss_pos(actions) or boss
                    bridge.move(boss.x, boss.z, radius=4.0, ttl=0.5)
                    time.sleep(0.15)
            except BridgeError as e:
                self._log(f"[보스] 브리지 이동 실패: {e}")
                return None
            finally:
                bridge.stop()
            time.sleep(0.3)
            after = api.position_or_last()
            if before is None or after is None:
                return None
            moved = (after.xz - before.xz).length
            self._log(f"[보스] 이동 거리 {moved:.2f} - 보스까지 {(boss - after.xz).length:.1f}m")
            if moved >= 0.3:
                return after, moved
            self._log("[보스] 안 움직였습니다. 컷신이 아직 끝나지 않은 것으로 보고 기다렸다가 다시 시도합니다.")
            if not self._countdown(4.0, "추가 대기", step=2.0):
                return None
        self._log("[보스] 전진을 확인하지 못했습니다. 다음 단계로 넘어갑니다.")
        return api.position_or_last(), 0.0

    def _forward_until_moved(self, api: GameSceneAPI, seconds: float):
        """W를 눌러 전진하되, 좌표로 실제 이동을 확인하고 안 되면 재시도한다.

        컷신 길이는 들쭉날쭉해서 정해둔 대기 시간보다 길면 W가 통째로 씹힌다.

        움직였으면 (도착 위치, 이동 거리)를, 확인하지 못했으면 None을 돌려준다.
        """
        for attempt in range(1, 4):
            if self.stopped():
                return None

            before = api.position() if api else None
            self._log(f"[보스] 교전 시작을 위해 W {seconds:.1f}초 전진 "
                      f"({attempt}회차)")
            self.kb.hold_for(["w"], seconds)
            time.sleep(0.4)
            after = api.position() if api else None

            if before is None or after is None:
                return None     # 좌표를 못 읽으면 확인할 방법이 없다. 눌렀으니 넘어간다.

            moved = (after.xz - before.xz).length
            self._log(f"[보스] 이동 거리 {moved:.2f} "
                      f"({before.x:.1f},{before.z:.1f} -> {after.x:.1f},{after.z:.1f})")
            if moved >= 0.3:
                return after, moved

            self._log("[보스] 안 움직였습니다. 컷신이 아직 끝나지 않은 것으로 보고 "
                      "기다렸다가 다시 시도합니다.")
            if not self._countdown(4.0, "추가 대기", step=2.0):
                return None

        self._log("[보스] 전진을 확인하지 못했습니다. 다음 단계로 넘어갑니다.")
        return None

    def _wait_for_clear(self, matcher: Matcher, win, dungeon=None,
                        api: Optional[GameSceneAPI] = None) -> bool:
        """'나가기' 버튼이 뜨기를 기다린다.

        이 버튼은 던전을 제대로 클리어했을 때만 나타난다. 즉 이게 이 봇의
        유일하게 믿을 수 있는 '완료' 근거다. 웨이포인트를 끝까지 따라갔다는
        것만으로는 클리어가 아니다 (보스를 잡아야 한다).

        판정 우선순위는 이렇다.

        1. '나가기'가 보이면 클리어. (성공)
        2. 마을이 보이면 실패. 실패 시 뜨는 '던전 나가기'를 누르지 않아도
           10~20초 뒤 자동 송환되므로, 팝업을 놓쳐도 이 조건에서 걸린다.
           덕분에 실패 판정이 특정 팝업 템플릿 하나에 의존하지 않는다.
        3. 실패 팝업이 보이면 눌러서 복귀를 앞당긴다. (없어도 2번이 처리한다)
        """
        timeout = self.settings.clear_timeout_sec
        next_stage = bool(dungeon and getattr(dungeon, "has_next_stage", False))
        self._status("보스전 / 클리어 대기")
        self._log(f"[클리어] '나가기' 버튼 대기 (최대 {timeout // 60}분)"
                  + (" / '다음 단계'가 뜨면 눌러줍니다" if next_stage else ""))
        if next_stage and not matcher.find_any(NEXT_STAGE_NAMES) \
                and not any(matcher.exists(n) for n in NEXT_STAGE_NAMES):
            self._log("[클리어] 경고: '다음 단계' 템플릿(pic)이 없습니다.")

        deadline = time.time() + timeout
        last_log = 0.0
        self._flow_end_since = None
        self._eng_hp = None                 # 보스 HP 가 줄고 있는지 (싸움이 붙었는지) 새로 본다
        self._far_since = None              # state of _follow_boss, fresh for every boss
        self._chase_hold = self._pillar_next = 0.0
        self._pillar_waited = self._gimmick_done = False
        leave_tried = False

        while time.time() < deadline:
            if self.stopped():
                return False

            # 게임의 진행 상태가 '끝났다'고 하면 그게 가장 확실하다. 클릭 없이 나간다.
            # 직접 나가기가 안 되면 아래의 화면 인식(나가기 버튼)이 이어받는다.
            if not leave_tried:
                ended = self._dungeon_ended()
                if ended is not None:
                    leave_tried = True
                    if self._leave_with_actions(matcher):
                        return ended
                    if self.stopped():
                        return False
                    self._log("[클리어] 직접 나가기가 확인되지 않습니다. 화면의 버튼을 찾습니다.")

            m = matcher.confirm("dungeon_clear", times=2, interval=0.4)
            if m:
                self._log(f"[클리어] '나가기' 발견 (점수 {m.score:.3f}) - 클리어 확인")
                return self._click_leave_and_return(matcher, win, m)

            # 던전에 따라 '나가기'보다 먼저 '다음 단계'가 뜬다. 눌러주면
            # 클리어까지 걸리는 시간이 줄어든다.
            if next_stage:
                nx = matcher.find_any(NEXT_STAGE_NAMES)
                if nx:
                    self._log(f"[클리어] '다음 단계' 발견 "
                              f"({nx.name}, 점수 {nx.score:.3f}) - 클릭")
                    self._click_at(win, nx.x, nx.y)
                    time.sleep(1.5)
                    continue

            # 실패하면 안 눌러도 자동 송환된다. 마을이 보이면 그걸로 실패 확정.
            if matcher.confirm("town", times=2, interval=0.5):
                self._log("[실패] 클리어 없이 마을로 송환되었습니다.")
                self._wait_town_loading()
                return False

            hit = None
            for name in FAILURE_NAMES:
                hit = matcher.confirm(name, times=2, interval=0.5)
                if hit:
                    break
            if hit:
                self._log(f"[실패] '{hit.name}' 확인 - '던전 나가기'를 눌러 복귀를 앞당깁니다.")
                self._click_at(win, hit.x, hit.y)
                self._wait_town_loading()
                if not self._wait_for_town(matcher, timeout=45.0):
                    self._log("[실패] 버튼을 눌렀지만 마을 확인이 안 됩니다. "
                              "자동 송환을 기다립니다.")
                    self._wait_for_town(matcher, timeout=45.0)
                return False

            self._handle_orb_pools(api, dungeon)
            self._follow_moved_boss(api)
            self._watch_half_attack(api, self._actions_bridge(), dungeon)
            self._handle_boss_gimmick(api, dungeon)
            # 반쪽 장판 동안 보스는 무적이라 HP 가 멈춘다 - '싸움이 안 붙었다'며 보스(빨간 쪽)에게 가지 않는다.
            if time.time() >= getattr(self, "_banmyeol_until", 0.0):
                self._engage_idle_boss(api, dungeon)

            now = time.time()
            if now - last_log > 30:
                last_log = now
                left = int(deadline - now)
                self._log(f"[클리어] 대기 중... 남은 시간 {left // 60}분 {left % 60}초")
            if dungeon is not None and getattr(dungeon, "boss_follow_pillar_at", None) is not None:
                self._follow_boss(api, dungeon)
            else:
                time.sleep(1.0)

        self._log(f"[클리어] {timeout // 60}분 안에 '나가기'가 안 떴습니다. 실패로 처리합니다.")
        return False

    def _boss_pos(self, b) -> Optional[Vec2]:
        """살아 있는 보스의 위치 (게임이 boss 로 표시한 것 중 최대 HP 가 가장 큰 것). 없으면 None."""
        try:
            reply = b.enemies(radius=400.0)
        except BridgeError:
            return None
        best = None
        for e in reply.get("enemies") or []:
            if not e.get("boss") or not e.get("has_pos") or (e.get("hp") or 0) <= 0:
                continue
            if best is None or (e.get("max_hp") or 0) > (best.get("max_hp") or 0):
                best = e
        if best is None:
            return None
        self._boss_y = float(best.get("y") or 0.0)     # 높이 (섬 위에 있는지 볼 때 쓴다)
        self._boss_hp = int(best.get("hp") or 0)        # 싸움이 붙었는지 볼 때 쓴다
        self._boss_max_hp = int(best.get("max_hp") or 0)
        return Vec2(float(best["x"]), float(best["z"]))

    def _mash_extra_skill(self, b, wait_appear: float = 4.0, max_sec: float = 75.0,
                          force_after_f: bool = False) -> int:
        """추가 스킬(~, 예: '모두 받아낸다!')이 떠 있는 동안 연속해서 누른다.

        '허식격참단' 게이지가 다 찰 때까지(최대 70초) 연타하며, 보스가 죽거나
        피해가 다시 들어가기 시작하거나 던전이 끝나면 즉시 멈춘다.
        """
        started = time.time()
        last_hit = None
        last_check = 0.0
        # 시작 HP 는 지금 다시 읽는다. 예전 값(몇 초 전)을 쓰면 그 사이 깎인 만큼이 '피해가 다시 들어감'으로 보여
        # 연타를 일찍 끊을 수 있다 (2026-12-01 09:28 연타 36회·5.7초 만에 끝나 방어막 실패).
        if force_after_f:
            try:
                self._boss_pos(b)
            except (BridgeError, LuaError):
                pass
        start_hp = getattr(self, "_boss_hp", 0)
        boss_missing = 0
        why = ""
        hits = 0
        while time.time() - started < max_sec and not self.stopped():
            used = b.use_extra_skill(force=False)
            now = time.time()
            if used:
                hits += 1
                last_hit = now
                if hits == 1:
                    sid, _, sk = used.partition("|")
                    self._log(f"[보스] 기믹 추가 스킬(~) 연타 시작 (슬롯 {sid}, 스킬 {sk}, 키 입력 없음)")
                time.sleep(0.08)
                continue
            # 추가 스킬 칸이 비면 기믹이 끝난 것이다 (예전엔 이걸로 47초쯤 끝났다). 단 기믹 F 뒤에는 30초 지나서만 -
            # 초반에 칸이 잠깐 떴다 비는 것으로 끊으면 방어막이 깨진다 (09:28 5.7초 만에 끝남). 30초 전엔 계속 누른다
            # (안 그러면 보스 HP 가 깎일 때까지 60초 넘게 눌러 기둥으로 늦게 간다, 09:31~14:05 판들).
            # 30초 뒤에도 칸이 최근(25초 이후)에 떠 있었던 경우만 본다 - 초반에만 잠깐 떴던 것은 무시하고 계속 누른다.
            if last_hit is not None and (not force_after_f
                                         or (now - started >= 30.0 and last_hit >= started + 25.0)):
                if now - last_hit >= 1.5:
                    why = "추가 스킬 칸이 1.5초 동안 비었음"
                    break
                time.sleep(0.08)
                continue
            elif force_after_f and now - started < 70.0:
                if now - last_check >= 1.0:
                    last_check = now
                    try:
                        st = b.state()
                        if st.get("dungeon_flow") != "Playing":
                            why = f"던전 진행 상태 {st.get('dungeon_flow')}"
                            break
                        if self._boss_pos(b) is None:
                            boss_missing += 1
                            if boss_missing >= 3:       # 한 번 안 보인 것으로는 끊지 않는다
                                why = "보스가 3초 동안 안 보임"
                                break
                        else:
                            boss_missing = 0
                            hp = getattr(self, "_boss_hp", 0)
                            if start_hp > 0 and hp < start_hp - max(1000, start_hp * 0.005):
                                why = f"보스 HP 가 다시 깎임 ({start_hp} -> {hp})"
                                break
                        if now - started >= 8.0:
                            evs = b.boss_events()
                            if any("BossSkillEnd" in ev for ev in evs):
                                why = "보스 스킬 끝 이벤트"
                                break
                    except (BridgeError, LuaError):
                        pass
                # 게임 함수로 슬롯 10 을 누른다 (~ 키가 하는 것과 같음 - 플러그인 추적으로 확인). 키는 안 누른다.
                b.use_extra_skill(force=True)
                hits += 1
                if hits == 1:
                    self._log("[보스] 기믹 추가 스킬(~) 연타 시작 - 슬롯 10 '모두 받아낸다!' (최대 70초, 키 입력 없음)")
                time.sleep(0.08)
                continue
            elif now - started >= wait_appear:
                break
            time.sleep(0.2)
        if hits:
            self._log(f"[보스] 기믹 추가 스킬(~) 연타 완료 ({hits}회, {time.time() - started:.1f}초"
                      + (f", 멈춘 이유: {why}" if why else "") + ")")
        return hits

    def _dash_to(self, api: GameSceneAPI, b, x: float, z: float) -> None:
        """팬텀 대시(E)를 켜고 목표 좌표까지 빠르게 이동한다."""
        try:
            b.move(x, z, radius=1.5, ttl=1.0)
            time.sleep(0.1)
            b.phantom_dash(True)
        except (BridgeError, LuaError) as e:
            self._log(f"[보스] 팬텀 대시 시작 실패 (일반 이동으로 진행): {e}")
        self._navigate_to(api, x, z, urgent=True)
        try:
            b.phantom_dash(False)
        except (BridgeError, LuaError):
            pass

    def _watch_half_attack(self, api: Optional[GameSceneAPI], b, dungeon) -> Optional[Tuple[float, float]]:
        """반쪽 장판(덴벨 '허식 반멸 사역') 대응. 장벽을 넘어 반대쪽 기둥으로 갔으면 그 기둥 좌표, 아니면 None.

        사용자 설명 (2026-12-01 그림): 예고가 끝나면 보스가 무적이 되어 한쪽 변 가운데로 가서 탱커가 있는 반쪽을
        친다. 그 사이에 가운데 '허식 장벽'을 넘어 반대쪽 기둥으로 가는 게 정답.
        예고 5초 전부터 0초 뒤 25초까지 0.5초마다 보스 위치(가벼운 /enemies)를 보고, 보스가 어느 변 가운데에
        도착했으면 그쪽 반이 빨간 쪽이다. 내가 그 반에 있으면 반대쪽 기둥으로 대시한다 (막히면 추종기가 점프).
        그동안 자동전투는 끈다 - 켜 두면 무적인 보스를 치러 빨간 쪽으로 도로 끌려간다.
        """
        half = getattr(dungeon, "boss_half", None) if dungeon is not None else None
        if not half or b is None or api is None:
            return None
        dbm_name, pillars, spots = half
        now = time.time()
        if now - getattr(self, "_half_polled", 0.0) < 0.5:
            return None
        self._half_polled = now
        try:
            for name, secs in b.boss_dbm().items():
                if dbm_name in name and 0 <= secs <= 5:
                    self._banmyeol_until = max(getattr(self, "_banmyeol_until", 0.0), now + secs + 25.0)
        except (BridgeError, LuaError, AttributeError):
            pass
        if now >= getattr(self, "_banmyeol_until", 0.0):
            if getattr(self, "_half_state", "") == "crossed":
                self._log("[보스] 반쪽 장판 끝 - 자동전투 다시 켬")
                self._set_auto_battle(True)
            self._half_state = ""
            return None
        if getattr(self, "_half_state", ""):
            return None             # 이번 패턴은 이미 처리했다
        boss = self._boss_pos(b)
        if boss is None:
            return None
        red = next((i for i, s in enumerate(spots) if (Vec2(*s) - boss).length <= 5.0), None)
        if red is None:
            return None
        cx = sum(p[0] for p in pillars) / len(pillars)
        cz = sum(p[1] for p in pillars) / len(pillars)
        nx, nz = spots[0][0] - cx, spots[0][1] - cz        # 장벽(가운데 선)의 법선

        def side(x: float, z: float) -> bool:
            return (x - cx) * nx + (z - cz) * nz > 0

        me = api.position_or_last()
        if me is None:
            return None
        red_side = side(*spots[red])
        if side(me.x, me.z) != red_side:
            self._half_state = "safe"
            self._log(f"[보스] 반쪽 장판 - 보스가 {red + 1}번 쪽 변 가운데로 갔고, 나는 반대쪽이라 그대로 있습니다")
            return None
        target = next(p for p in pillars if side(*p) != red_side)
        self._half_state = "crossed"
        self._log(f"[보스] 반쪽 장판 - 내 쪽이 빨간 쪽입니다. 허식 장벽을 넘어 반대쪽 기둥으로 갑니다 "
                  f"(x={target[0]:.1f}, z={target[1]:.1f}, 자동전투 끔)")
        self._set_auto_battle(False)
        self._dash_to(api, b, *target)
        return target

    def _escape_after_gimmick(self, api: GameSceneAPI, b, target: Tuple[float, float], dungeon=None) -> None:
        """기믹 종료 직후 전투하지 않고 팬텀 대시(E)로 안전 좌표(기둥)까지 빠르게 이동한 뒤 기둥 F 를 누른다."""
        ex, ez = target
        self._log(f"[보스] 기믹 종료 - 전투 없이 팬텀 대시(E)로 기둥 이동 (x={ex:.2f}, z={ez:.2f})")
        self._dash_to(api, b, ex, ez)
        # 기둥까지는 싸우지 않고 가려고 자동전투를 꺼 뒀다 (_handle_boss_gimmick). 도착했으면 다시 켠다 -
        # 침식이 77 이 될 때까지 기둥 앞에서 기다리는 동안 가만히 서 있지 않게 (사용자 요청, 2026-12-01).
        if self.settings.auto_attack and self._set_auto_battle(True):
            self._log("[보스] 기둥 도착 - 자동전투 다시 켬 (키 입력 없음)")
        if getattr(dungeon, "boss_follow_pillar_at", None) is not None:
            return                      # _follow_boss comes back to a pillar when the buff is high enough
        cond = getattr(dungeon, "boss_pillar_buff", None) if dungeon is not None else None
        if cond is not None:
            self._press_pillar_on_buff(b, *cond, pillar=(ex, ez), api=api, dungeon=dungeon)
            return
        self._log("[보스] 기둥 도착 - 상호작용(F) 확인")
        wait_end = time.time() + 2.5
        while time.time() < wait_end and not self.stopped():
            try:
                prompts = b.interactions()
                pillar = next((i for i in prompts if i.get("btn") not in (FLOAT_BTN, 2150)), None)
                if pillar is not None and b.interact(pillar["uuid"]):
                    self._log(f"[보스] 기둥 정화 F 실행 (버튼 {pillar.get('btn')}, 상호작용 {pillar.get('cfg')}, 키 입력 없음)")
                    break
            except (BridgeError, LuaError):
                break
            time.sleep(0.25)

    # 60초로는 모자랐다 (2026-12-01 08:15 기둥 대기 60초 끝에 침식 64, 10초에 13씩 오르던 중 - 조금만 더 있으면 77).
    def _press_pillar_on_buff(self, b, buff_id: int, min_layer: int, btn: int, wait: float = 120.0,
                              pillar: Optional[Tuple[float, float]] = None,
                              api: Optional[GameSceneAPI] = None, dungeon=None) -> None:
        """기둥 앞에서 내 버프 층(덴벨: 허식 침식)이 min_layer 이상이 되는 순간 기둥 F 를 누른다.

        예전에는 기둥에 닿자마자 눌렀다 (사용자: "침식 수치가 80 이상일 때 누르라니까 달려가자마자 누르더라").
        침식은 0.5초쯤마다 3씩 오르고 80 근처에서 금방 떨어지므로(실측 77->60, 79->62) 게임이 매 프레임 보다가
        넘는 프레임에 누른다 (actions.press_on_buff). 기다리는 동안은 자리를 지킨다(F 사거리).
        """
        try:
            now_layer = b.buff_layer(buff_id)
            b.press_on_buff(buff_id, min_layer, btn, ttl=wait)
        except (BridgeError, LuaError) as e:
            self._log(f"[보스] 기둥 대기 걸기 실패: {e}")
            return
        self._log(f"[보스] 기둥 도착 - 침식 {now_layer} / {min_layer} 이 되면 기둥 정화 F 를 누릅니다 (최대 {wait:.0f}초)")
        end = time.time() + wait + 2.0
        state = ""
        last_note = 0.0
        seen_best = int(now_layer or 0) if str(now_layer or 0).isdigit() else 0
        while time.time() < end and not self.stopped():
            try:
                state = b.press_on_buff_state()
            except (BridgeError, LuaError):
                state = ""
            if state.startswith("done"):
                layer = state.partition("|")[2]
                self._log(f"[보스] 침식 {layer} - 기둥 정화 F 실행 (버튼 {btn}, 키 입력 없음)")
                return
            if state.startswith("expired") or state == "cancel":
                break
            # 반쪽 장판이 기둥 쪽으로 오면 장벽을 넘어 반대쪽 기둥에서 계속 기다린다 (사용자: 그게 정답).
            moved = self._watch_half_attack(api, b, dungeon)
            if moved is not None:
                pillar = moved
            # 자동전투로 싸우다 기둥에서 밀려나면 F 가 안 닿는다 (05:27 침식 78 이었는데 기둥에서 3.4m 라 못 누름).
            # 1.5m 넘게 벗어나면 다시 붙는다.
            if pillar is not None:
                try:
                    st = b.state()
                    dx, dz = float(st["x"]) - pillar[0], float(st["z"]) - pillar[1]
                    if (dx * dx + dz * dz) ** 0.5 > 1.5:
                        b.move(pillar[0], pillar[1], radius=0.8, ttl=0.6)
                except (BridgeError, LuaError, KeyError, TypeError, ValueError):
                    pass
            if time.time() - last_note >= 10.0:
                last_note = time.time()
                try:
                    lay = b.buff_layer(buff_id)
                    seen_best = max(seen_best, int(lay or 0))
                    self._log(f"      침식 {lay} / {min_layer} 기다리는 중")
                except (BridgeError, LuaError, TypeError, ValueError):
                    pass
            time.sleep(0.3)
        try:
            b.press_on_buff_cancel()
        except (BridgeError, LuaError):
            pass
        best = state.partition("|")[2] if state.startswith("expired") else f"{seen_best} (10초마다 본 값)"
        self._log(f"[보스] {wait:.0f}초 동안 침식이 {min_layer} 에 닿지 않아 기둥을 누르지 않았습니다 (최고 {best})")

    FOLLOW_FAR = 7.0            # the boss is out of reach from here on
    FOLLOW_STOP = 4.5           # close enough, leave the rest to auto battle
    FOLLOW_RUN = 14.0           # farther than this: run there instead of walking
    FOLLOW_AFTER_SEC = 1.0      # out of reach this long before walking (leaping skills go out and back)

    def _follow_boss(self, api: Optional[GameSceneAPI], dungeon, secs: float = 3.0) -> None:
        """Stay with the boss for a few seconds; the patterns (half floor, invulnerable, gimmick F) keep priority.

        Called from the clear wait in place of its one second sleep. The screen checks there are slow, so this has its
        own quick loop.
        """
        b = self._actions_bridge()
        if api is None or b is None or self._move_bridge() is None:
            time.sleep(1.0)
            return
        end = time.time() + secs
        while time.time() < end and not self.stopped():
            try:
                self._follow_boss_tick(api, b, dungeon)
                if self._bridge_state().get("dungeon_flow") != "Playing":
                    return
            except (BridgeError, LuaError, KeyError, TypeError, ValueError):
                pass
            time.sleep(0.25)

    def _follow_boss_tick(self, api: GameSceneAPI, b, dungeon) -> None:
        self._watch_half_attack(api, b, dungeon)
        if time.time() < getattr(self, "_banmyeol_until", 0.0):
            self._far_since = None
            return
        self._handle_boss_gimmick(api, dungeon)
        now = time.time()
        if self.stopped() or b.actor_state() == 9 or now < getattr(self, "_banmyeol_until", 0.0):
            self._far_since = None
            return
        if self._pillar_when_high(api, b, dungeon):
            return
        boss, me = self._boss_pos(b), api.position_or_last()
        if boss is None or me is None or abs(getattr(self, "_boss_y", me.y) - me.y) > 10.0:
            self._far_since = None
            return
        # Just went to the middle for the invulnerable phase: stay there for its F.
        if now - getattr(self, "_gimmick_center_tried", 0.0) < 6.0:
            self._far_since = None
            return
        gap = (boss - me.xz).length
        far = getattr(self, "_far_since", None)
        if gap <= self.FOLLOW_STOP or (far is None and gap <= self.FOLLOW_FAR):
            self._far_since = None
            return
        if far is None:
            self._far_since = far = now
            self._chase_hold = now + 4.0
        if now - far < self.FOLLOW_AFTER_SEC:
            return
        way = (boss - me.xz).normalized()
        tx, tz = boss.x - way.x * 4.0, boss.z - way.z * 4.0
        if gap > self.FOLLOW_RUN:
            self._log(f"[보스] 보스를 따라갑니다 (보스까지 {gap:.0f}m)")
            self._navigate_to(api, tx, tz)
            self._far_since = None
        else:
            b.move(tx, tz, radius=0.5, ttl=0.7)

    def _pillar_when_high(self, api: GameSceneAPI, b, dungeon) -> bool:
        """Go to the nearer pillar when the erosion is high, press its F, come back. True if it went."""
        cond, half = getattr(dungeon, "boss_pillar_buff", None), getattr(dungeon, "boss_half", None)
        if cond is None or half is None:
            return False
        buff_id, press_at, btn = cond
        layer = b.buff_layer(buff_id)
        if layer < dungeon.boss_follow_pillar_at:
            self._pillar_waited = False
            return False
        now = time.time()
        # Waited in vain before: only go again once it can be pressed right away.
        if now < getattr(self, "_pillar_next", 0.0) or (getattr(self, "_pillar_waited", False) and layer < press_at):
            return False
        # The invulnerable phase with its F in the middle starts at 70-75 % HP. Do not be away at a pillar then.
        hp, top = getattr(self, "_boss_hp", 0) or 0, getattr(self, "_boss_max_hp", 0) or 0
        if top > 0 and 0.68 <= hp / top <= 0.80 and not getattr(self, "_gimmick_done", False):
            return False
        me = api.position_or_last()
        if me is None:
            return False
        px, pz = min(half[1], key=lambda p: (Vec2(*p) - me.xz).length)
        self._log(f"[보스] 침식 {layer} - 기둥으로 갑니다 (x={px:.1f}, z={pz:.1f})")
        self._far_since = None
        paused = self._set_auto_battle(False)
        try:
            self._dash_to(api, b, px, pz)
        finally:
            if paused:
                self._set_auto_battle(True)
        self._press_pillar_on_buff(b, buff_id, press_at, btn, wait=10.0, pillar=(px, pz), api=api, dungeon=dungeon)
        self._pillar_next = time.time() + 5.0
        if b.press_on_buff_state().startswith("done"):
            time.sleep(1.5)
            after = b.buff_layer(buff_id)
            self._log(f"[보스] 기둥 정화 뒤 침식 {after}")
            if after >= press_at:
                self._pillar_next = time.time() + 30.0      # it did nothing: do not run to and fro
        else:
            self._pillar_waited = True
        self._chase_hold = time.time() + 4.0
        return True

    DEALER_PHASE = (0.68, 0.80)     # boss HP where the invulnerable phase starts (70.0-75.0 % in the logs)
    DEALER_PHASE_MIN = 20.0         # shorter than this was not the phase (it lasts 66-68 s)
    DEALER_PHASE_MAX = 70.0         # nobody hits the boss: go back anyway

    def _dealer_phase(self, api: GameSceneAPI, b, dungeon) -> None:
        """Invulnerable phase for a dealer route: no gimmick F and no mashing in the middle. Go to a pillar at once,
        stay there, purify when the erosion is up, and go back to the boss when its HP falls again."""
        if getattr(self, "_gimmick_done", False):
            return
        now = time.time()
        boss = self._boss_pos(b)
        hp, top = getattr(self, "_boss_hp", 0) or 0, getattr(self, "_boss_max_hp", 0) or 0
        low, high = self.DEALER_PHASE
        if boss is None or top <= 0 or not low <= hp / top <= high or now < getattr(self, "_banmyeol_until", 0.0):
            self._gimmick_hp = (None, now)
            return
        prev, since = getattr(self, "_gimmick_hp", (None, now))
        if prev != hp or now < getattr(self, "_chase_hold", 0.0):
            self._gimmick_hp = (hp, now)
            return
        me = api.position_or_last()
        if now - since < 1.5 or me is None or b.actor_state() == 9:
            return
        px, pz = min(dungeon.boss_half[1], key=lambda p: (Vec2(*p) - me.xz).length)
        self._log(f"[보스] 무적 감지 - 딜러용: 참격은 막지 않고 기둥에서 기다립니다 (x={px:.1f}, z={pz:.1f})")
        self._status("보스 무적 - 기둥에서 대기")
        buff_id, press_at, btn = dungeon.boss_pillar_buff
        start, next_press, missing, why = now, 0.0, 0, "시간 초과"
        paused = self._set_auto_battle(False)       # it would run back to the boss
        try:
            self._dash_to(api, b, px, pz)
            while time.time() - start < self.DEALER_PHASE_MAX:
                if self.stopped():
                    return
                try:
                    self._watch_half_attack(api, b, dungeon)
                    if time.time() < getattr(self, "_banmyeol_until", 0.0):
                        why = "반쪽 장판"
                        break
                    if b.actor_state() == 9:
                        why = "사망"
                        break
                    st = b.state()
                    if st.get("dungeon_flow") != "Playing":
                        why = "던전 끝"
                        break
                    missing = missing + 1 if self._boss_pos(b) is None else 0
                    if missing >= 5:
                        why = "보스가 안 보임"
                        break
                    if not missing and self._boss_hp < hp - top * 0.003:
                        why = "보스 HP 가 다시 깎임"
                        break
                    if (Vec2(px, pz) - Vec2(float(st["x"]), float(st["z"]))).length > 1.5:
                        b.move(px, pz, radius=0.8, ttl=0.7)
                    elif time.time() >= next_press and b.buff_layer(buff_id) >= press_at:
                        self._press_pillar_on_buff(b, buff_id, press_at, btn, wait=2.0, pillar=(px, pz),
                                                   api=api, dungeon=dungeon)
                        next_press = time.time() + 8.0
                        time.sleep(1.0)
                        self._log(f"[보스] 기둥 정화 뒤 침식 {b.buff_layer(buff_id)}")
                except (BridgeError, LuaError, KeyError, TypeError, ValueError):
                    pass
                time.sleep(0.3)
            took = time.time() - start
            self._gimmick_done = took >= self.DEALER_PHASE_MIN and why in ("보스 HP 가 다시 깎임", "시간 초과")
            self._log(f"[보스] 기둥 대기 끝 ({took:.0f}초, {why})")
        finally:
            # After crossing the barrier the half floor code turns it on again itself.
            if paused and getattr(self, "_half_state", "") != "crossed":
                self._set_auto_battle(True)
            self._gimmick_hp = (None, time.time())
            self._eng_hp = None
            self._status("보스전 / 클리어 대기")

    def _handle_boss_gimmick(self, api: Optional[GameSceneAPI], dungeon) -> None:
        """보스전 중 기믹 F -> 추가 스킬(~) 연타를 처리한다 (미망・검은 안개 요새 등).

        1) 추가 스킬(~)이 이미 떠 있으면 끝날 때까지 연타한다.
        2) 기믹 F(예: 버튼 2150 '이 공격을 받아라!')가 보이면 가까이 가서 누른 뒤 ~ 를 연타한다.
        3) boss_gimmick_center 가 있고 보스 HP 가 2.5초 이상 멈추면(무적 페이즈) 중앙으로 이동해 F 를 찾아 누르고 ~ 를 연타한다.
        """
        if not (dungeon and getattr(dungeon, "boss_gimmick_f_tilde", False)):
            return
        b = self._actions_bridge()
        if b is None or api is None:
            return
        now = time.time()
        if now - getattr(self, "_gimmick_polled", 0.0) < 0.7:
            return
        self._gimmick_polled = now
        if getattr(self, "_boss_dealer", False) and getattr(dungeon, "boss_half", None):
            self._dealer_phase(api, b, dungeon)
            return
        try:
            if self._mash_extra_skill(b, wait_appear=0.0, max_sec=18.0):
                return
            prompts = b.interactions()
        except (BridgeError, LuaError):
            return

        # 2150('이 공격을 받아라!') 우선, 없으면 부유(FLOAT_BTN)·기둥 정화 외의 기믹 F.
        # 기둥 정화 F(boss_pillar_buff 의 버튼, 덴벨 1003)는 침식이 찼을 때만 누르는 것이다 - 여기서 누르면 헛쓴다
        # (2026-12-01 08:00:06·08:01:42 침식 0~3 에서 '기믹 F' 로 눌러 버림).
        pillar = getattr(dungeon, "boss_pillar_buff", None)
        skip_btns = {FLOAT_BTN} | ({pillar[2]} if pillar else set())
        prompt = next((i for i in prompts if i.get("btn") == 2150), None)
        if prompt is None:
            prompt = next((i for i in prompts if i.get("btn") not in skip_btns), None)

        center = getattr(dungeon, "boss_gimmick_center", None)
        need_center = False
        # '허식 반멸 사역' 예고가 곧 끝나거나 막 끝났으면 보스가 무적이어도 중앙으로 가지 않는다. 중앙은 반쪽 장판의
        # 가운데 선('허식 장벽', 밟으면 안 됨) 위다 (2026-12-01 08:33:03 예고 0초에 중앙으로 대시 -> 08:33 연속 사망).
        try:
            for name, secs in b.boss_dbm().items():
                if "반멸" in name and 0 <= secs <= 5:
                    self._banmyeol_until = max(getattr(self, "_banmyeol_until", 0.0), now + secs + 15.0)
        except (BridgeError, LuaError, AttributeError):
            pass
        banmyeol = now < getattr(self, "_banmyeol_until", 0.0)
        if prompt is None and center is not None and not banmyeol:
            # 보스 HP 가 85% 미만으로 깎인 뒤 멈췄는지(70% 무적 페이즈) 추적한다.
            boss_pos = self._boss_pos(b)
            hp = getattr(self, "_boss_hp", 0)
            max_hp = getattr(self, "_boss_max_hp", 0)
            if boss_pos is not None and hp > 0 and max_hp > 0 and hp < max_hp * 0.85:
                prev_hp, since = getattr(self, "_gimmick_hp", (None, now))
                if prev_hp != hp or now < getattr(self, "_chase_hold", 0.0):
                    # Out of reach and on the way to the boss: the HP stands still because nobody hits it.
                    self._gimmick_hp = (hp, now)
                elif now - since >= 2.0 and now - getattr(self, "_gimmick_center_tried", 0.0) >= 12.0:
                    need_center = True

        if prompt is None and not need_center:
            return

        paused = False
        try:
            paused = self._set_auto_battle(False)
            if prompt is None and need_center:
                self._gimmick_center_tried = time.time()
                cx, cz = center
                me = api.position_or_last()
                if me is None or (Vec2(cx, cz) - me.xz).length > 2.5:
                    self._log(f"[보스] 무적 감지 - 팬텀 대시(E)로 중앙 이동 (x={cx:.1f}, z={cz:.1f})")
                    self._dash_to(api, b, cx, cz)
                wait_end = time.time() + 4.0
                while time.time() < wait_end and not self.stopped():
                    prompts = b.interactions()
                    prompt = next((i for i in prompts if i.get("btn") == 2150), None)
                    if prompt is None:
                        prompt = next((i for i in prompts if i.get("btn") not in skip_btns), None)
                    if prompt is not None:
                        break
                    if self._mash_extra_skill(b, wait_appear=0.0, max_sec=18.0):
                        return
                    time.sleep(0.25)
                if prompt is None:
                    return
            else:
                px, pz = prompt.get("x"), prompt.get("z")
                me = api.position_or_last()
                if px is not None and pz is not None and me is not None:
                    if (Vec2(px, pz) - me.xz).length > 2.5:
                        self._log(f"[보스] 기믹 F 위치로 이동 (x={px:.1f}, z={pz:.1f}, 버튼 {prompt.get('btn')})")
                        self._navigate_to(api, px, pz, urgent=True)

            if not b.interact(prompt["uuid"]):
                return
            self._log(f"[보스] 기믹 F 실행 (버튼 {prompt.get('btn')}, 상호작용 {prompt.get('cfg')}, 키 입력 없음)")
            self._gimmick_done = True
            self._mash_extra_skill(b, wait_appear=4.5, max_sec=75.0, force_after_f=True)
            escape = getattr(dungeon, "boss_gimmick_escape", None)
            if escape is not None and not self.stopped():
                self._escape_after_gimmick(api, b, escape, dungeon)
        except (BridgeError, LuaError) as e:
            self._log(f"[보스] 기믹 처리 중 오류: {e}")
        finally:
            if paused:
                self._set_auto_battle(True)

    # 윌다(황폐한 정원) '헤루가의 그림자' (사용자 설명 2026-12-15, 22:01 실측):
    # 보스 둘레 약 10m 에 초록 구슬 4개·파란 장판 4개가 생긴다. 구슬 위에 서면 구슬이 1~2m 뒤로 따라오고,
    # 장판 2m 안에 들어오면 약 2초 뒤 구슬이 사라지며 그 장판은 보스 자리로 옮겨진다(다 쓴 장판).
    # 개체 목록 전체(EntityDict)를 읽어야 보여서 무겁다 - 보스 HP 45% 아래에서만, 2초에 한 번만 본다.
    ORB_BOSS_RATIO = 0.45
    ORB_TAKE_DIST = 1.0         # 구슬에 이만큼 붙으면 따라오기 시작한다 (실측: 구슬 자리에 서면 붙음)
    ORB_LOST_DIST = 5.0         # 데리고 가던 구슬이 이보다 멀어지면 다시 데리러 간다

    def _orb_scan(self, b, ball_id: Tuple[int, ...], pool_id: int, boss: Optional[Vec2]):
        reply = b.enemies(radius=45.0, dicts="EntityDict")
        balls: Dict[str, Vec2] = {}
        pools: List[Vec2] = []
        for e in reply.get("enemies") or []:
            if e.get("type") != "EntDummy" or not e.get("has_pos"):
                continue
            p = Vec2(float(e["x"]), float(e["z"]))
            if e.get("base_id") in ball_id:
                balls[str(e["id"])] = p
            elif e.get("base_id") == pool_id and (boss is None or (p - boss).length > 2.5):
                pools.append(p)          # 보스 자리로 옮겨진 장판은 이미 쓴 것
        return balls, pools

    ORB_OVERSHOOT = 1.5     # 구슬은 캐릭터 약 1m 뒤를 따라온다 - 장판을 이만큼 지나쳐 서야 구슬이 들어간다 (사용자 그림)

    @classmethod
    def _orb_stand(cls, ball: Vec2, pool: Vec2) -> Vec2:
        """구슬이 있는 곳에서 장판으로 곧게 가서, 장판 한가운데를 ORB_OVERSHOOT 만큼 지나친 자리.

        방향은 이때 한 번 정한다. 매번 '구슬 -> 장판' 방향을 새로 재면 구슬이 장판 가운데에 다다랐을 때
        방향이 뒤집혀 캐릭터가 되돌아가며 구슬을 끌고 나온다.
        """
        d = pool - ball
        if d.length < 0.3:
            return pool
        return Vec2(pool.x + d.x / d.length * cls.ORB_OVERSHOOT, pool.z + d.z / d.length * cls.ORB_OVERSHOOT)

    @staticmethod
    def _orb_follow_buff(b) -> bool:
        """내게 '구슬이 따라오는 지목'(버프 884641)이 붙어 있는지."""
        try:
            return b.lua("local m = Z.BuffMgr:GetBuffItemMap(Z.EntityMgr.PlayerUuid) "
                         "return m ~= nil and m[884641] ~= nil") == "true"
        except (BridgeError, LuaError):
            return False

    def _handle_orb_pools(self, api: Optional[GameSceneAPI], dungeon) -> None:
        cfg = getattr(dungeon, "boss_orb_pool", None) if dungeon is not None else None
        if not cfg or api is None:
            return
        b = self._actions_bridge()
        if b is None:
            return
        now = time.time()
        if now - getattr(self, "_orb_polled", 0.0) < 2.0:
            return
        self._orb_polled = now
        ball_id, pool_id = cfg
        try:
            boss = self._boss_pos(b)
            hp, mx = getattr(self, "_boss_hp", 0), getattr(self, "_boss_max_hp", 0)
            if boss is not None and mx > 0 and hp > mx * self.ORB_BOSS_RATIO:
                return
            balls, pools = self._orb_scan(b, ball_id, pool_id, boss)
        except (BridgeError, LuaError):
            return
        if not balls or not pools:
            return

        self._log(f"[보스] 헤루가의 그림자 - 초록 구슬 {len(balls)}개를 파란 장판 {len(pools)}개에 넣습니다 "
                  f"(자동전투 잠시 끔, 키 입력 없음)")
        paused = self._set_auto_battle(False)
        done = 0
        target: Optional[str] = None
        carrying = False
        pool: Optional[Vec2] = None
        since = time.time()
        took_at: Optional[Vec2] = None      # 데리러 갈 때 구슬 자리 (구슬이 움직였으면 따라오는 것)
        stand: Optional[Vec2] = None        # 구슬을 데리고 가서 설 자리 (장판을 지나친 곳)
        last_diag = 0.0
        deadline = time.time() + 120.0
        try:
            while time.time() < deadline and not self.stopped():
                balls, pools = self._orb_scan(b, ball_id, pool_id, boss)
                if not balls or not pools:
                    break
                pos = api.position_or_last()
                if pos is None:
                    time.sleep(0.5)
                    continue
                me = pos.xz
                if target not in balls:
                    if target is not None:
                        done += 1
                        self._log(f"      구슬 {done}개 사라짐 ({time.time() - since:.1f}초)")
                    target = min(balls, key=lambda k: (balls[k] - me).length)
                    carrying, pool, since, took_at = False, None, time.time(), balls[target]
                elif time.time() - since > 30.0:
                    # 한 구슬에 30초 넘게 걸리면 (못 데려가는 자리 등) 다른 구슬로 바꾼다
                    others = [k for k in balls if k != target]
                    if others:
                        self._log("      구슬 하나에 30초가 넘어 다른 구슬로 바꿉니다")
                        target = min(others, key=lambda k: (balls[k] - me).length)
                        carrying, pool, since, took_at = False, None, time.time(), balls[target]
                ball = balls[target]
                gap = (ball - me).length
                # 따라오는지: 게임이 내게 '구슬이 따라오는 지목'(884641)을 붙였거나, 구슬이 처음 자리에서 움직였다.
                follow_buff = self._orb_follow_buff(b)
                moved = took_at is not None and (ball - took_at).length > 0.8
                if not carrying and gap <= 3.0 and (follow_buff or moved):
                    carrying = True
                    pool = min(pools, key=lambda p: (p - ball).length)
                    stand = self._orb_stand(ball, pool)
                    self._log(f"      구슬이 따라옵니다 (지목 {'있음' if follow_buff else '없음'}, 구슬 {gap:.1f}m) "
                              f"- 장판으로 갑니다 (x={pool.x:.1f}, z={pool.z:.1f}, {(pool - me).length:.1f}m)")
                elif carrying and gap > self.ORB_LOST_DIST:
                    self._log(f"      구슬이 {gap:.1f}m 떨어졌습니다 - 다시 데리러 갑니다")
                    carrying, pool, took_at, stand = False, None, ball, None
                if carrying and pool is not None and not any((p - pool).length < 0.5 for p in pools):
                    pool = min(pools, key=lambda p: (p - ball).length)     # 그 장판이 먼저 쓰였다
                    stand = self._orb_stand(ball, pool)
                if carrying and stand is not None:
                    dest, radius = stand, 0.4
                    if (dest - me).length <= radius and pool is not None and (ball - pool).length > 1.2:
                        # 섰는데 구슬이 장판에 안 들어왔다 - 지금 구슬 자리에서 다시 곧게 지나친다
                        stand = self._orb_stand(ball, pool)
                        dest = stand
                else:
                    dest, radius = ball, 0.2                        # 구슬 바로 위에 선다
                if (dest - me).length > radius:
                    b.move(dest.x, dest.z, radius=radius, ttl=1.2)
                if time.time() - last_diag >= 1.5:
                    last_diag = time.time()
                    to_pool = f", 구슬-장판 {(ball - pool).length:.1f}m" if pool is not None else ""
                    self._log(f"        [구슬] 나 ({me.x:.1f},{me.z:.1f}) 구슬 ({ball.x:.1f},{ball.z:.1f}) {gap:.1f}m"
                              f"{to_pool} 지목 {int(follow_buff)} {'데려가는 중' if carrying else '데리러 가는 중'}")
                time.sleep(0.5)
            else:
                if not self.stopped():
                    self._log("[보스] 120초 안에 구슬을 다 못 넣었습니다 - 다시 싸웁니다")
            if target is not None and not self.stopped():
                try:
                    left, _ = self._orb_scan(b, ball_id, pool_id, boss)
                except (BridgeError, LuaError):
                    left = {}
                if not left:
                    self._log("[보스] 구슬을 다 넣었습니다 - 다시 싸웁니다")
        except (BridgeError, LuaError) as e:
            self._log(f"[보스] 구슬 기믹 처리 중 오류: {e}")
        finally:
            if paused:
                self._set_auto_battle(True)

    def _follow_moved_boss(self, api: Optional[GameSceneAPI]) -> None:
        """보스가 다른 섬으로 날아가 '부유' F 가 떴으면: 눌러서 날아가고, 내린 뒤 보스 옆까지 간다.

        F 를 누르면 떠오르기만 하고, 방향은 직접 잡아서 보스가 있는 섬까지 날아가야 한다 (사용자 설명).
        섬은 머리 위 높은 곳에 떠 있어서, 올라가는 중에 보스 쪽으로 가면 섬 밑면에 막힌다 (사용자 설명).
        그래서 두 단계로 난다 (사람이 한 그대로):
          1) 섬보다 높아질 때까지: 보스에서 BOSS_FLY_OUT 만큼 바깥쪽으로 비켜서 올라간다.
          2) 섬보다 높아지거나(보스 높이 + BOSS_FLY_ABOVE) 더 안 올라가면(부유의 최고 높이): 보스 쪽으로 가서,
             BOSS_FLY_NEAR 안에 오면 스틱을 놓아 내려앉는다.
        보스 위치는 매번 다시 읽는다. 날아가는 동안 자동전투는 끈다 - 켜 둔 채로는 무적인 보스를 치려고
        캐릭터를 붙잡았다 (안개 속 사냥터에서 본 것).
        """
        b = self._actions_bridge()
        if b is None or api is None:
            return
        now = time.time()
        if now - getattr(self, "_float_polled", 0.0) < 0.7:
            return
        self._float_polled = now
        try:
            prompts = b.interactions()
        except (BridgeError, LuaError):
            return
        prompt = next((i for i in prompts if i.get("btn") == FLOAT_BTN), None)
        if prompt is None:
            # 보스전 중에 다른 F 가 뜨면 한 번씩 적어 둔다 - 버튼 번호가 다른 던전/패턴을 맞출 때 쓴다.
            seen = self.__dict__.setdefault("_boss_prompts_seen", set())
            for i in prompts:
                if i.get("btn") not in seen:
                    seen.add(i.get("btn"))
                    self._log(f"[보스] 보스전 중 F 프롬프트가 보입니다 (버튼 {i.get('btn')}, 상호작용 {i.get('cfg')}) "
                              "- 봇이 아는 것이 아니라 누르지 않습니다")
            return
        boss = self._boss_pos(b)
        me0 = api.position_or_last()
        if boss is not None and me0 is not None and getattr(self, "_boss_y", me0.y) - me0.y < BOSS_FLY_MIN_RISE:
            # F 는 떴는데 보스가 아직 낮다 (날아오르는 중). 지금 뜨면 바로 '섬보다 높다'로 잘못 보고 내려온다
            # (실제로 그랬다: 보스 높이 303 일 때 눌러서 2초 만에 다시 바닥). 보스가 올라갈 때까지 기다린다.
            return
        where = f" (보스 x={boss.x:.0f}, z={boss.z:.0f})" if boss else ""
        self._log(f"[보스] '부유' F 가 떴습니다 - 보스가 다른 섬으로 갔습니다. 눌러서 날아갑니다{where}")
        self._status("보스 따라 부유 중")
        paused = self._set_auto_battle(False)
        try:
            if not b.interact(prompt["uuid"]):
                self._log("[보스] '부유'를 누르지 못했습니다 (프롬프트가 사라짐).")
                return
            started, took_off, flow_seen, last_say = time.time(), False, False, 0.0
            above = False                   # 섬보다 높이 올라왔다 -> 이제 보스 쪽으로
            landing = False                 # 보스 근처에 와서 스틱을 놓았다
            last_exit = 0.0                 # 마지막으로 부유 끝내기(Q)를 시킨 시각
            top_y, top_since = None, time.time()
            while time.time() - started < 45.0 and not self.stopped():
                state = b.actor_state()
                if state in AIR_STATES:
                    took_off = True
                    flow_seen = flow_seen or state == 16
                    boss = self._boss_pos(b) or boss
                    here = b.state()
                    if boss is None or not here.get("has_pos"):
                        time.sleep(0.15)
                        continue
                    me = Vec2(float(here["x"]), float(here["z"]))
                    y = float(here["y"])
                    # 더 안 올라가면(0.2 이상 오르지 않은 채 1초) 부유의 최고 높이다.
                    if top_y is None or y > top_y + 0.2:
                        top_y, top_since = y, time.time()
                    stalled = time.time() - top_since >= 1.0
                    if not above and (y >= getattr(self, "_boss_y", y) + BOSS_FLY_ABOVE or stalled):
                        above = True
                        self._log(f"[보스]   섬보다 높이 올라왔습니다 (높이 {y:.0f}, 보스 {getattr(self, '_boss_y', 0):.0f}) "
                                  "- 보스 쪽으로 갑니다")
                    if above and (boss - me).length <= BOSS_FLY_NEAR:
                        # 섬 위, 보스 근처다. 스틱을 놓고 부유를 끝낸다 - 게임에서는 Q 를 눌러야 내려온다
                        # (사용자 설명). 부유 버튼이 부유 중에 하는 것(Flow(false))을 직접 시킨다.
                        if not landing:
                            landing = True
                            b.stop()
                            self._log(f"[보스]   섬 위 보스 근처 - 부유를 끝내고 내려옵니다 (높이 {y:.0f}, Q 와 같음)")
                        if state == 16 and time.time() - last_exit >= 0.8:
                            last_exit = time.time()
                            try:
                                b.flow_exit()
                            except (BridgeError, LuaError) as e:
                                self._log(f"[보스]   부유 끝내기 실패: {e}")
                        time.sleep(0.15)
                        continue
                    if above:
                        tx, tz, rad = boss.x, boss.z, BOSS_FLY_NEAR
                    else:
                        way = me - boss
                        if way.length < 1.0:
                            way = Vec2(1.0, 0.0)
                        out = boss + way.normalized() * BOSS_FLY_OUT
                        tx, tz, rad = out.x, out.z, 1.0
                    st = b.move(tx, tz, radius=rad, ttl=0.5)
                    if time.time() - last_say >= 3.0:
                        last_say = time.time()
                        self._log(f"[보스]   {'보스 쪽으로' if above else '섬 바깥으로 비켜 올라가는 중'} - "
                                  f"높이 {y:.0f}, 보스까지 {(boss - me).length:.0f}m")
                elif took_off or time.time() - started > 4.0:
                    break                   # 내렸다 (또는 끝내 안 떴다)
                time.sleep(0.15)
            b.stop()
            pos = api.position_or_last()
            boss = self._boss_pos(b) or boss
            if not took_off:
                self._log("[보스] '부유'를 눌렀는데 뜨지 않았습니다.")
                return
            gap = (boss - pos.xz).length if (boss is not None and pos is not None) else None
            below = (getattr(self, "_boss_y", pos.y) - pos.y) if pos is not None else 0.0
            self._log(f"[보스] 착지 (부유 {time.time() - started:.0f}초)"
                      + (f" - 보스까지 {gap:.0f}m" if gap is not None else "")
                      + (f", 보스보다 {below:.0f}m 아래" if below > 3.0 else ""))
            if below > 10.0:
                # 섬에 못 올라가고 바닥으로 떨어졌다. 바닥에서 보스 밑으로 걸어가 봐야 소용없다 -
                # 바닥에 내리면 '부유' F 가 다시 뜨므로 다음 차례에 다시 날아오른다.
                self._log("[보스] 섬에 못 올라갔습니다. '부유' F 가 다시 뜨면 다시 날아오릅니다.")
                return
            if gap is not None and gap > 8.0 and not self.stopped():
                # 보스 한가운데로 가면 몸이 걸린다. 보스 4m 앞까지만.
                way = (boss - pos.xz).normalized()
                tx, tz = boss.x - way.x * 4.0, boss.z - way.z * 4.0
                self._log(f"[보스] 보스 옆으로 갑니다 (x={tx:.1f}, z={tz:.1f})")
                self._navigate_to(api, tx, tz)
        except (BridgeError, LuaError) as e:
            self._log(f"[보스] 부유 중 오류: {e}")
        finally:
            if paused:
                self._set_auto_battle(True)
            self._status("보스전 / 클리어 대기")

    def _engage_idle_boss(self, api: Optional[GameSceneAPI], dungeon) -> None:
        """보스전인데 싸움이 안 붙어 있으면 보스 쪽으로 간다.

        보스방에 들어가 '앞으로 n초'를 했는데 컷신이 늦게 풀려 거의 못 가면 그 자리에 서서 15분을 기다렸다
        (거룡의 발톱: 1.4m 가고 보스까지 15.5m). 그래서 클리어를 기다리는 동안: 보스 HP 가 BOSS_IDLE_SEC 동안
        안 줄었고 보스가 BOSS_ENGAGE_DIST 보다 멀면 보스 4m 앞까지 걸어간다.
        정해진 자리에 서 있어야 하는 보스(boss_target 이 있는 던전)와, 섬처럼 머리 위에 있는 보스(부유가 처리)는 건드리지 않는다.
        """
        if api is None or (dungeon is not None and getattr(dungeon, "boss_target", None) is not None):
            return
        b = self._actions_bridge()
        if b is None or self._move_bridge() is None:
            return
        now = time.time()
        if now - getattr(self, "_eng_polled", 0.0) < 1.0:
            return
        self._eng_polled = now
        boss = self._boss_pos(b)
        hp = getattr(self, "_boss_hp", None)
        if boss is None:
            self._eng_hp, self._eng_since = None, now
            return
        if getattr(self, "_eng_hp", None) is None:
            self._eng_hp, self._eng_since = hp, now
            return
        if hp is not None and self._eng_hp is not None and hp < self._eng_hp:
            self._eng_hp, self._eng_since = hp, now          # 맞고 있다
            return
        if now - self._eng_since < BOSS_IDLE_FAR_SEC:
            return
        me = api.position_or_last()
        if me is None:
            return
        if abs(getattr(self, "_boss_y", me.y) - me.y) > 10.0:
            return                          # 보스가 머리 위(섬)에 있다 - 부유 쪽이 처리한다
        gap = (boss - me.xz).length
        if gap <= BOSS_FAR_DIST and now - self._eng_since < BOSS_IDLE_SEC:
            return                          # 가까우면 보스가 먼저 다가오거나 싸움이 붙을 수 있으니 조금 더 본다
        if gap <= BOSS_ENGAGE_DIST:
            # 붙어 있는데 안 맞는다. 잠깐이면 무적 구간일 수 있으니 기다리고, BOSS_KICK_SEC 넘게 그대로면
            # 자동전투가 꺼진 것으로 보고 다시 걸어 준다 (보스방 컷신 뒤에 꺼진 채로 15분을 서 있었다).
            if now - self._eng_since >= BOSS_KICK_SEC:
                self._kick_auto_battle(f"보스 옆({gap:.0f}m)인데 {now - self._eng_since:.0f}초 동안 "
                                       "보스 HP 가 그대로입니다")
                self._eng_since = time.time()
            return
        way = (boss - me.xz).normalized()
        tx, tz = boss.x - way.x * 4.0, boss.z - way.z * 4.0
        self._log(f"[보스] {now - self._eng_since:.0f}초 동안 보스 HP 가 그대로입니다 - 싸움이 안 붙었습니다. "
                  f"보스 쪽으로 갑니다 (보스까지 {gap:.0f}m)")
        self._status("보스에게 접근 중")
        try:
            self._navigate_to(api, tx, tz)
        finally:
            self._status("보스전 / 클리어 대기")
            self._eng_since = time.time()

    def _click_at(self, win, x: int, y: int) -> None:
        # 클릭은 화면 좌표에 떨어진다. 게임이 뒤에 있으면 다른 창을 누르게 된다.
        activate(win.hwnd)
        sx, sy = win.rect.to_screen(x, y)
        mouse_click(sx, sy)

    def _click_leave_and_return(self, matcher: Matcher, win, match) -> bool:
        """'나가기'를 누르고 마을 복귀를 확인한다."""
        self._status("마을 복귀 중")
        for attempt in range(1, 4):
            self._click_at(win, match.x, match.y)
            time.sleep(2.0)
            self._confirm_popup(matcher, win)
            if not self._wait_town_loading():
                return False
            if self._wait_for_town(matcher, timeout=60.0):
                self._log("[복귀] 마을 도착 확인")
                return True
            again = matcher.find("dungeon_clear")
            if not again:
                # 버튼은 사라졌는데 마을 확인이 안 된다. 로딩이 길 수 있다.
                if self._wait_for_town(matcher, timeout=60.0):
                    self._log("[복귀] 마을 도착 확인")
                    return True
                break
            match = again
            self._log(f"[복귀] '나가기'가 아직 있습니다. 재시도 ({attempt}회차)")

        self._log("[복귀] 마을 복귀를 확인하지 못했습니다.")
        return False

    def _wait_town_loading(self) -> bool:
        """던전 -> 마을 로딩을 기다린다. 중지되면 False.

        입장할 때와 같은 이유다. 로딩 중에는 키가 씹히고 화면 인식도 못 믿는다.
        지역명이 뜨는 시점과 실제로 조작이 되는 시점이 다르기 때문에, 확인이
        됐더라도 이만큼은 그냥 기다린다.
        """
        wait = self.settings.town_load_wait_sec
        if wait <= 0:
            return True
        self._status("마을 로딩 대기")

        # 브리지가 있으면 '마을이고 로딩이 끝났다'를 직접 확인한다. 정해둔 시간보다
        # 일찍 끝나면 일찍, 오래 걸리면 그만큼 기다린다.
        if self._bridge is not None and self._bridge_ok:
            self._log("[복귀] 마을 로딩 대기 (게임 상태로 확인)")
            arrived = self._wait_state(
                lambda st: st.get("scene") in dungeon_ids.TOWN_SCENE_IDS
                and not st.get("ui_loading") and st.get("has_pos"), 45.0)
            if self.stopped():
                return False
            if arrived:
                time.sleep(1.5)     # 화면이 다 그려지고 조작이 풀릴 여유
                return True
            self._log("[복귀] 게임 상태로는 마을 도착을 확인하지 못했습니다.")

        self._log(f"[복귀] 마을 로딩 대기 {wait:.0f}초")
        return self._countdown(wait, "마을 로딩")

    def _confirm_popup(self, matcher: Matcher, win) -> bool:
        """'정말 나가시겠습니까' 류 확인 팝업이 떠 있으면 눌러준다.

        '나가기'를 눌러도 이 팝업을 안 치우면 던전 안에 그대로 남는다.
        """
        for name in FAILURE_NAMES:
            hit = matcher.find(name)
            if hit:
                self._log(f"[복귀] 확인 팝업 '{hit.name}' 클릭")
                self._click_at(win, hit.x, hit.y)
                time.sleep(1.5)
                return True
        return False

    def _ensure_in_town(self, matcher: Matcher, win) -> bool:
        """다음 회차를 시작하기 전에 마을에 있는지 확인하고, 아니면 나온다.

        이전 회차가 클리어/실패 처리를 거쳐 끝났다면 이미 마을이다. 하지만
        캘리브레이션 실패처럼 던전 '중간'에 실패하면 던전 안에 남는다. 그 상태로
        다음 회차를 시작하면 마을 포탈을 찾겠다고 F만 반복하다 끝난다
        (실제로 그렇게 됐다).

        던전 안 HUD에 '던전 나가기 [P]'가 있으므로 P로 나간다.
        """
        # 여기서는 API를 안 믿는다. scene.name이 던전 안에서 갱신되는지 아직
        # 확인이 안 됐다 — 만약 마을 이름 그대로라면 던전 안에서 '마을이다'가
        # 되어 다음 회차를 던전 안에서 시작해버린다. 화면만 보고 보수적으로
        # 판단하고, 나간 뒤의 확인(_wait_for_town)에서만 API를 쓴다.
        if matcher.find("town") or self._bridge_in_town():
            return True

        self._status("던전 이탈 중")

        # 브리지가 있으면 키 대신 게임에 직접 나가기를 요청해본다.
        b = self._actions_bridge()
        if b is not None:
            try:
                self._log("[복귀] 아직 던전 안입니다. 게임에 직접 나가기를 요청합니다.")
                b.leave_dungeon()
                if self._wait_town_loading() and \
                        self._wait_for_town(matcher, timeout=30.0):
                    self._log("[복귀] 마을 도착 확인")
                    return True
            except (BridgeError, LuaError) as e:
                self._log(f"[복귀] 직접 나가기 실패: {e}")
            if self.stopped():
                return False

        self._log("[복귀] 아직 던전 안입니다. P로 나갑니다.")
        activate(win.hwnd)

        for attempt in range(1, 4):
            if self.stopped():
                return False
            self.kb.tap("p", duration=0.08)
            time.sleep(1.5)
            self._confirm_popup(matcher, win)
            if not self._wait_town_loading():
                return False

            if self._wait_for_town(matcher, timeout=45.0):
                self._log("[복귀] 마을 도착 확인")
                return True
            self._log(f"[복귀] 아직 마을이 아닙니다. 재시도 ({attempt}회차)")

        self._log("[복귀] 던전에서 못 나왔습니다. 다음 회차를 시작할 수 없습니다.")
        return False

    def _bridge_in_town(self) -> bool:
        """브리지가 '지금 마을이고 로딩 중이 아니다'라고 하는가.

        게임 안에서 직접 읽는 값이라 화면이 가려져 있어도 틀리지 않는다.
        """
        st = self._bridge_state()
        return bool(st) and st.get("scene") in dungeon_ids.TOWN_SCENE_IDS \
            and not st.get("ui_loading")

    def _in_town(self, matcher: Matcher) -> bool:
        """마을인지 판정. 화면과 게임의 장면 번호 두 근거를 쓴다.

        화면(좌상단 지역명)만 보면, 클리어 보상창처럼 화면을 덮는 UI가 떠 있는
        동안 '마을이 아니다'가 되어버린다. 장면 번호는 화면에 뭐가 떠 있든 상관없다.
        """
        return bool(matcher.find("town")) or self._bridge_in_town()

    def _wait_for_town(self, matcher: Matcher, timeout: float = 60.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.stopped():
                return False
            if self._in_town(matcher):
                return True
            time.sleep(1.0)
        return False

    # --- 메인 -------------------------------------------------------------

    def run(self) -> None:
        s = self.settings
        self.stats.started_at = time.time()
        self._push()

        try:
            dungeon = find(s.dungeon)
            if dungeon is None:
                self._log(f"[오류] 모르는 던전입니다: {s.dungeon}")
                self._status("오류")
                return

            wp_path = routes.chosen_path(s, dungeon.file_id,
                                         routes.variant(s.difficulty, s.route_level or s.master_level), WAYPOINT_DIR)
            try:
                route = load_route(wp_path)
                # Set in the route file: its user leaves blocking the big slash to others (see _dealer_phase).
                self._boss_dealer = routes.is_dealer(wp_path)
            except (FileNotFoundError, ValueError) as e:
                self._log(f"[오류] {e}")
                self._status("오류")
                return
            self._log(f"[준비] {dungeon.name_kr} / {s.difficulty_label} "
                      f"- 웨이포인트 {len(route)}개 ({os.path.basename(wp_path)})")
            if dungeon.enter_target:
                tx, tz = dungeon.enter_target
                self._log(f"[준비] 입장 후 장치 좌표 ({tx:.1f}, {tz:.1f})로 이동 -> F")
            else:
                self._log(f"[준비] 입장 후 W {dungeon.enter_walk_sec:.1f}초 전진 -> F")
            steps = []
            if dungeon.boss_approach_sec:
                known = boss_points.get(dungeon.file_id, s.difficulty)
                if known:
                    steps.append(f"교전 시작 지점 ({known[0]:.1f}, {known[1]:.1f})로 이동 "
                                 f"(브리지 없으면 W {dungeon.boss_approach_sec:.1f}초)")
                else:
                    steps.append(f"W {dungeon.boss_approach_sec:.1f}초 전진 "
                                 "(도착 지점을 기억해서 다음부터는 키 없이 갑니다)")
            if dungeon.boss_target:
                bx, bz = dungeon.boss_target
                when = "보스와 싸우다 피해가 멈추면 " if dungeon.boss_target_when_stalled else ""
                steps.append(f"{when}교전 지점 ({bx:.2f}, {bz:.2f})로 이동")
            after = (" -> " + " -> ".join(steps)) if steps else ""
            if dungeon.boss_cutscene_sec or after:
                self._log(f"[준비] 보스방: 컷신 최대 "
                          f"{dungeon.boss_cutscene_sec:.0f}초 대기 (끝나고 보스가 보이면 바로){after}")

            win = find_game_window()
            if win is None:
                self._log("[오류] 게임 창을 찾지 못했습니다.")
                self._status("오류")
                return

            # 이 창에 붙은 브리지를 고른다. 좌표 · 적 목록도 여기서 읽는다.
            self._win = win
            # 키 입력은 앞에 있는 창으로 간다. 누르는 그 순간에 게임을 앞으로 가져온다
            # (이미 앞이면 아무 일도 없다). 브리지로 도는 동안에는 키를 누를 일이 거의
            # 없어서 게임 창이 뒤에 그대로 있는다.
            self.kb.before_press = lambda: activate(win.hwnd)
            found = bridge_for_window(win)
            api, ok, msg = pick_scene_api(found)
            self._log(f"[API] {msg}")
            if not ok:
                self._status("오류")
                return

            # 지난번에 게임 안에서 누른 정지가 남아 있으면 푼다 (안 풀면 시작하자마자
            # 멈춘다).
            if s.move_backend == "auto":
                self._bridge = found
                if self._bridge is not None:
                    self._bridge.resume()
                if self._move_bridge() is not None:
                    try:
                        st = self._bridge.state()
                        role = {"leader": "파티장", "member": "파티원",
                                "solo": "솔로"}.get(party_role_of(st), "역할 모름")
                        self._log(f"[브리지] 포트 {st.get('port', 8990)} / {role}")
                    except BridgeError:
                        pass
                    if s.use_game_actions:
                        self._log("[브리지] 입장 · 던전 시작 · 나가기 · 자동전투 · 상호작용을 "
                                  "클릭/키 없이 게임에 직접 시킵니다 (안 먹으면 그 동작만 기존 방식)")
                        self._log("[브리지] 컷신 자동 스킵: "
                                  + ("켜짐" if s.skip_cutscenes else "꺼짐"))

            templates = all_templates(
                dungeon.file_id, s.difficulty,
                s.master_level if s.difficulty == "Master" else None,
                dungeon.boss_image, dungeon.has_next_stage)
            matcher = Matcher(Screen(win), templates)

            # F 지점과 워프 지점. 게임 안에서 녹화한 경로는 그 정보가 파일에 들어 있고,
            # dungeons.py 의 번호는 예전 경로 기준이라 맞지 않는다 - 파일 것만 쓴다.
            # 예전 방식의 파일은 지금까지처럼 dungeons.py 에 적어둔 번호를 쓴다.
            if route.self_described:
                actions = route.actions()
                self._warps = route.warps()
            else:
                actions = dict(dungeon.waypoint_actions)
                actions.update(route.actions())
                self._warps = tuple(sorted(set(dungeon.warp_waypoints) | set(route.warps())))
            if actions:
                # 액션 번호가 경로 밖이면 조용히 무시된다. 눈에 띄게 알린다.
                numbers = {wp.number for wp in route.points}
                missing = sorted(n for n in actions if n not in numbers)
                self._log(f"[준비] 지점 액션 {actions}")
                if missing:
                    self._log(f"[준비] 경고: {missing}번은 이 경로({len(route)}개)에 "
                              "없습니다. 해당 액션은 실행되지 않습니다.")
            if self._warps:
                self._log(f"[준비] 워프 지점 {list(self._warps)}"
                          " - 워프를 확인하고 넘어갑니다 (키로 걸을 때는 방향도 다시 잽니다)")

            # 목표는 '완료 횟수'다. 실패한 시도는 목표에서 차감되지 않고
            # 다시 시도한다. 다만 연속 실패가 쌓이면 뭔가 근본적으로
            # 잘못된 것이므로 멈춘다.
            goal = s.goal          # 0이면 무제한
            if goal:
                self._log(f"[준비] 목표: {goal}회 완료")
            else:
                self._log("[준비] 목표: 무제한 (중지할 때까지)")

            def goal_reached() -> bool:
                return bool(self.loot_got) or bool(goal) and self.stats.completed >= goal

            if s.loot_target:
                self._log(f"[예약] 찾는 장비: {loot.text(s.loot_target)}")
                self._look_for_loot()       # what is in the bag already does not count

            while not goal_reached() and not self.stopped():
                self.stats.attempts += 1
                self._push()
                if self._party_role() == "leader":
                    self._party_tag_on(dungeon)
                progress = f"완료 {self.stats.completed}/{goal}" if goal \
                    else f"완료 {self.stats.completed} (무제한)"
                self._log(f"\n===== {progress} "
                          f"| {self.stats.attempts}번째 시도 =====")

                try:
                    ok = self._run_once(api, matcher, win, route, actions, dungeon)
                except EntryError as e:
                    self._log(f"[진입 실패] {e}")
                    ok = False
                except CalibrationError as e:
                    self._log(f"[캘리브레이션 실패] {e}")
                    ok = False
                except Exception as e:
                    self._log(f"[예외] {type(e).__name__}: {e}")
                    ok = False

                # 집계를 중지 확인보다 먼저 한다.
                #  - 완주한 직후 중지를 눌렀다면 그 완료는 세어야 한다.
                #  - 반대로 중지 때문에 중단된 것은 '실패'가 아니다.
                #    실패로 세면 연속 실패 카운터까지 올라가서, 다시 시작했을 때
                #    멀쩡한 설정이 문제 있는 것처럼 보인다.
                # 공유된 경로면 클리어/실패를 서버에 보낸다 (중지로 끝난 판은 빼고)
                # 다른 단계 파일(마스터 6 에서 마스터 1 파일)로 돈 판은 그 파일의 기록을 흐리므로 안 보낸다
                rv = routes.variant(s.difficulty, s.route_level or s.master_level)
                if (ok or not self.stopped()) and not routes.borrowed(wp_path, dungeon.file_id, rv):
                    routes.report_async(wp_path, ok, getattr(s, "device_id", ""), self._log)
                if ok:
                    self.stats.completed += 1
                    self.stats.consecutive_failures = 0
                    done = f"{self.stats.completed}/{goal}" if goal \
                        else str(self.stats.completed)
                    self._log(f"[진행] 완료 {done}")
                elif self.stopped():
                    self._log("[진행] 중지 요청으로 중단 (실패로 세지 않음)")
                else:
                    done = f"{self.stats.completed}/{goal}" if goal \
                        else str(self.stats.completed)
                    self.stats.failed += 1
                    self.stats.consecutive_failures += 1
                    self._log(f"[진행] 실패 (연속 {self.stats.consecutive_failures}회) "
                              f"- 완료는 {done} 유지")
                self._look_for_loot()
                self._push()

                if self.stopped():
                    break

                if self.stats.consecutive_failures >= s.max_consecutive_failures:
                    self._log(f"[중단] {s.max_consecutive_failures}회 연속 실패했습니다. "
                              "설정이나 화면 상태를 확인하세요.")
                    break

                # 다음 회차는 마을 포탈부터 시작한다. 던전 중간에 실패했다면
                # 아직 던전 안이므로 먼저 나와야 한다.
                if not goal_reached() and s.auto_enter:
                    if not self._ensure_in_town(matcher, win):
                        break
                    time.sleep(2.0)

            if goal_reached():
                self.outcome = "done"
                self._status("완료")
            elif self.stopped():
                self.outcome = "stopped"
                self._status("중지됨")
            else:
                self.outcome = "failed"
                self._status("중단됨")

        finally:
            # 진행 시간을 여기서 멈춘다 (완료든 중지든). 패널은 다음 시작까지 이 값을 보여준다.
            if self.stats.started_at and not self.stats.finished_at:
                self.stats.finished_at = time.time()
            # 어떤 경로로 끝나든 키는 떼고, 끝났다는 사실은 반드시 알린다.
            try:
                self.kb.release_all()
            except Exception:
                pass
            # 이동 명령과, 자동전투를 붙잡아두던 것을 푼다. 봇이 끝난 뒤에는 게임이
            # 평소대로 돌아가야 한다 (자동전투 상태 자체는 건드리지 않는다).
            try:
                if self._bridge is not None:
                    self._bridge.stop()
                    self._bridge.release_actions()
            except Exception:
                pass
            try:
                self._party_tag_off()
            except Exception:
                pass
            try:
                self._push()
            except Exception:
                pass
            try:
                self.on_finished()
            except Exception:
                pass
