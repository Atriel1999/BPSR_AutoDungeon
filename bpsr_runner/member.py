"""파티원으로 따라 돌기.

파티원은 던전을 고르지도 열지도 않는다. 파티장이 입장을 누르면 뜨는 확인만 받아주고,
들어간 뒤에는 그 던전을 평소처럼 돈다. 그래서 '시작' 버튼도 던전 선택도 없다 -
패널의 "던전 입장 자동 확인"을 켜 두면 이 루프가 계속 돈다:

    1. 파티장의 입장 확인 창이 뜨기를 기다린다 (게임에 직접 물어본다)
    2. (켜져 있으면) 슈퍼 에너지 디저트를 먹는다
    3. 확인에 '수락'으로 답한다
    4. 들어간 던전이 무엇인지 scene 번호로 알아낸다 (dungeon_ids.json)
    5. 파티장의 봇이 이 판을 오토던전으로 돌리고 있을 때만 (party_signal.py - 파티 설명의 표시)
       그 던전을 한 판 돈다 - 평소의 BotRunner 를 파티원 역할로 한 번 돌린다.
       파티장이 손으로 들어간 판이면 따라 들어가기만 하고 움직이지 않는다
    6. 마을로 나오면 (켜져 있으면) 공명 인장이 200개인지 보고 엘리트 상점에서 산다 (shop.py), 그리고 1번으로

웨이포인트가 없는 던전이면 확인만 받아주고 따라 들어가서 서 있는다 (걸을 길을 모른다).

5번은 누가 누르지 않아도 시작된다. 그래서 도는 동안에는 패널에 '중단' 버튼이 나온다
(stop_run). 그 판만 멈춘다 - 스위치는 켜진 채라, 마을로 나오면 다음 입장을 다시 받는다.
"""

import dataclasses
import os
import threading
import time
from typing import Callable, Optional

from . import dungeon_ids, party_signal, shop
from . import routes
from .bridge import BridgeError, LuaError
from .dungeons import DUNGEONS

POLL_SEC = 0.7              # 확인 창이 떴는지 물어보는 간격
# 자동 수락 플러그인이 있으면 그쪽이 창을 보고 0.7초쯤 뒤에 받는다. 이만큼 기다려 보고 안 받았으면 직접 받는다.
AUTOACCEPT_WAIT = 2.5
ENTER_TIMEOUT = 120.0       # 수락한 뒤 던전에 들어가기까지 기다리는 시간


class MemberLoop(threading.Thread):
    def __init__(self, get_bridge: Callable, settings, make_runner: Callable,
                 on_log: Callable[[str], None], on_status: Callable[[str], None],
                 waypoint_dir: str = "waypoints"):
        super().__init__(daemon=True)
        self.get_bridge = get_bridge        # 지금 붙어 있는 브리지 (없으면 None)
        self.settings = settings
        self.make_runner = make_runner
        self.on_log = on_log
        self.on_status = on_status
        self.waypoint_dir = waypoint_dir
        self.completed = 0
        self.failed = 0
        self._stop_flag = threading.Event()
        self._inner = None                  # 지금 돌고 있는 한 판 (BotRunner)
        self._run_stopped = False           # 그 판을 사용자가 '중단'으로 멈췄다

    # --- 바깥에서 ------------------------------------------------------------

    def stop(self) -> None:
        self._stop_flag.set()
        inner = self._inner
        if inner is not None:
            inner.stop()

    def stopped(self) -> bool:
        return self._stop_flag.is_set()

    def in_run(self) -> bool:
        """지금 던전을 돌고 있는가 (입장을 기다리는 중이 아니라)."""
        return self._inner is not None

    def stop_run(self) -> None:
        """지금 돌고 있는 판만 멈춘다. 루프는 계속 돈다 (다음 입장은 다시 받는다)."""
        inner = self._inner
        if inner is not None:
            self._run_stopped = True
            inner.stop()

    # --- 도우미 --------------------------------------------------------------

    def _sleep(self, seconds: float) -> None:
        self._stop_flag.wait(seconds)

    def _state(self) -> dict:
        b = self.get_bridge()
        if b is None:
            return {}
        try:
            return b.state()
        except BridgeError:
            return {}

    def _in_town(self, st: dict) -> bool:
        return st.get("scene") in dungeon_ids.TOWN_SCENE_IDS

    def _eat_dessert(self, b) -> None:
        """디저트를 먹고 먹혔는지 확인한다 (runner._eat_dessert 의 파티원 판 - 가방은 열지 않는다)."""
        try:
            count, active = b.dessert_state()
            if active:
                self.on_log(f"[디저트] 효과가 이미 켜져 있습니다 - 먹지 않습니다 (가방에 {count}개)")
                return
            if count == 0:
                self.on_log("[디저트] 가방에 슈퍼 에너지 디저트가 없습니다. 건너뜁니다.")
                return
            b.dessert_use()
            deadline = time.time() + 8.0
            while time.time() < deadline and not self.stopped():
                self._sleep(0.4)
                now = b.dessert_state()
                if now[1] or (count > 0 and 0 <= now[0] < count):
                    self.on_log(f"[디저트] 먹었습니다 - 효과 {'켜짐' if now[1] else '확인 중'} (남은 {now[0]}개)")
                    return
            self.on_log("[디저트] 먹지 못했습니다 - 효과가 보이지 않습니다. 이번 판은 디저트 없이 돕니다.")
        except (BridgeError, LuaError) as e:
            self.on_log(f"[디저트] 확인하지 못했습니다: {e}")

    def _spend_seals(self) -> None:
        """공명 인장이 다 찼으면(200) 엘리트 상점에서 산다 (runner._spend_seals 의 파티원 판).

        마을에서, 판이 끝나고 돌아온 뒤에 부른다 - 인장은 던전을 깨야 늘어나므로 그때만 보면 된다.
        입장 확인 창이 떴을 때 사면 수락이 늦어지므로 그때는 사지 않는다.
        """
        if not getattr(self.settings, "seal_shop", True) or self.stopped():
            return
        b = self.get_bridge()
        if b is None or not getattr(self.settings, "use_game_actions", True):
            return
        if not self._in_town(self._state()):
            return
        try:
            if b.join_pending():
                return
        except (BridgeError, LuaError):
            pass
        self.on_status("상점 확인")
        try:
            shop.spend_seals(b, self.on_log, self.stopped, picks=self.settings.shop_items,
                              order=self.settings.shop_order, counts=self.settings.shop_counts)
        except Exception as e:          # 상점 때문에 입장을 못 받는 일은 없게 한다
            self.on_log(f"[상점] 건너뜁니다: {e}")

    # --- 본체 ----------------------------------------------------------------

    def run(self) -> None:
        self.on_log("[파티원] 파티장의 던전 입장을 기다립니다.")
        seals_due = True                        # 켜자마자 한 번, 그 뒤로는 판이 끝날 때마다 본다
        try:
            while not self.stopped():
                self.on_status("입장 대기")
                b = self.get_bridge()
                if b is None:
                    self._sleep(1.0)
                    continue
                if seals_due and self._in_town(self._state()):
                    seals_due = False
                    self._spend_seals()
                    continue
                try:
                    pending = b.join_pending()
                except (BridgeError, LuaError):
                    pending = False             # 로딩 중이거나 게임이 잠깐 답을 못 했다
                if not pending:
                    self._sleep(POLL_SEC)
                    continue

                self.on_status("입장 확인")
                self.on_log("[파티원] 입장 확인 창이 떴습니다.")
                if self.settings.cheerup_treat and self._in_town(self._state()):
                    self._eat_dessert(b)
                if self.stopped():
                    break
                if self._accepted_elsewhere(b):
                    # 같은 확인에 수락을 두 번 보내면 서버가 그것을 다른 파티원의 수락으로 세는
                    # 것으로 보인다 (안 누른 사람까지 끌려 들어간다). 그래서 플러그인이 받았으면 보내지 않는다.
                    self.on_log("[파티원] 자동 수락 플러그인이 받았습니다 - 따로 보내지 않습니다.")
                else:
                    try:
                        b.reply_join(True)
                        self.on_log("[파티원] 수락했습니다 (클릭 없음).")
                    except (BridgeError, LuaError) as e:
                        self.on_log(f"[파티원] 수락하지 못했습니다: {e}")
                        self._sleep(2.0)
                        continue

                scene = self._wait_inside()
                if scene is None:
                    continue                    # 취소됐거나 못 들어갔다. 다시 기다린다.
                self._run_dungeon(scene)
                seals_due = True
        finally:
            self.on_status("대기")
            self.on_log("[파티원] 자동 확인을 멈췄습니다.")

    def _accepted_elsewhere(self, b) -> bool:
        """자동 수락 플러그인이 이 확인을 받았는가 (받았으면 True - 우리는 보내지 않는다).

        그 플러그인이 없거나 '파티 입장 확인' 스위치가 꺼져 있으면 아무도 받지 않으므로,
        AUTOACCEPT_WAIT 동안 지켜보다가 False. 그사이 창이 닫혔으면(이미 끝났다) True.
        """
        deadline = time.time() + AUTOACCEPT_WAIT
        while time.time() < deadline and not self.stopped():
            try:
                if b.join_handled():
                    return True
                if not b.join_pending():
                    return True
            except (BridgeError, LuaError):
                return False
            self._sleep(0.25)
        return False

    def _wait_inside(self) -> Optional[str]:
        """수락한 뒤 던전에 들어갈 때까지 기다린다. 들어간 scene 번호, 못 들어갔으면 None."""
        self.on_status("던전 로딩 중")
        deadline = time.time() + ENTER_TIMEOUT
        quiet_since = None
        while time.time() < deadline and not self.stopped():
            st = self._state()
            scene = st.get("scene")
            if scene and not self._in_town(st) and not st.get("ui_loading") and st.get("has_pos"):
                self.on_log(f"[파티원] 던전에 들어왔습니다 (scene {scene}).")
                return str(scene)
            # 마을에 그대로 있고 로딩도 없으면 입장이 취소된 것이다 (다른 파티원이 거절 등).
            if st and self._in_town(st) and not st.get("ui_loading"):
                quiet_since = quiet_since or time.time()
                if time.time() - quiet_since > 25.0:
                    self.on_log("[파티원] 입장이 진행되지 않습니다. 다시 기다립니다.")
                    return None
            else:
                quiet_since = None
            self._sleep(0.5)
        return None

    def _wait_town(self, timeout: float = 1800.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline and not self.stopped():
            st = self._state()
            if st and self._in_town(st) and not st.get("ui_loading"):
                return
            self._sleep(1.0)

    def _leader_signal(self, scene: str) -> tuple:
        """파티장 봇이 이 던전을 돌리고 있다는 표시를 읽는다. (같은 던전인가, 읽은 표시 또는 None).

        표시는 파티장이 '시작'을 누를 때 달리므로 들어온 시점에는 이미 있어야 하지만, 파티
        정보가 늦게 올 수 있어서 못 봤으면 서버에 다시 물어보며 몇 번 더 본다.
        """
        tag = None
        for attempt in range(4):
            if self.stopped():
                break
            b = self.get_bridge()
            if b is None:
                self._sleep(1.0)
                continue
            try:
                if attempt:
                    b.team_refresh()
                    self._sleep(1.2)
                tag = party_signal.read(b.team_desc()[2])
            except (BridgeError, LuaError):
                tag = None
            if tag is not None and str(tag[0]) == str(scene):
                return True, tag
        return False, tag

    def _run_dungeon(self, scene: str) -> None:
        ok, tag = self._leader_signal(scene)
        if not ok:
            if tag is None:
                self.on_log("[파티원] 파티장이 오토던전으로 시작한 판이 아닙니다 (파티 설명에 표시 없음). "
                            "따라 들어오기만 했습니다.")
            else:
                self.on_log(f"[파티원] 파티장 봇의 표시는 다른 던전({tag[0]})입니다. 지금은 {scene} - "
                            "따라 들어오기만 했습니다.")
            self.on_status("안 따라감 - 파티장이 오토던전으로 시작한 판이 아님")
            self._wait_town()
            return
        found = dungeon_ids.find(scene)
        if found is None:
            self.on_log(f"[파티원] 이 던전(scene {scene})이 무엇인지 모릅니다. 따라 들어오기만 했습니다.")
            self.on_status("안 따라감 - 봇이 모르는 던전 (봇 업데이트 필요)")
            self._wait_town()
            return
        file_id, difficulty = found
        # 마스터 단계는 파티장 표시(#AD던전.단계)에 있다. 단계마다 웨이포인트 파일이 다르다.
        level = str(tag[1]) if difficulty == "Master" and tag and int(tag[1] or 0) > 0 else None
        rv = routes.variant(difficulty, level)
        dungeon = DUNGEONS.get(file_id)
        name = dungeon.name_kr if dungeon else file_id
        if not routes.run_routes(file_id, rv, self.waypoint_dir):
            self.on_log(f"[파티원] {name} ({routes.variant_label(rv)})의 웨이포인트가 없습니다. 따라 들어오기만 했습니다.")
            self.on_status("안 따라감 - 이 PC에 이 던전 웨이포인트가 없음")
            self._wait_town()
            return

        self.on_log(f"[파티원] {name} ({routes.variant_label(rv)}) - 한 판 돕니다.")
        # 이 판만을 위한 설정. 패널에서 고른 던전은 파티원에게 의미가 없다.
        one = dataclasses.replace(
            self.settings, dungeon=file_id, season=dungeon.season if dungeon else self.settings.season,
            difficulty=difficulty, master_level=None, route_level=level, repeat_limited=True, repeat_count=1,
            auto_enter=True, party_role="member", cheerup_treat=False,
            loot_target=None, queue=[],
            seal_shop=False)                        # 상점은 마을로 나온 뒤 이 루프가 들른다
        one.save = lambda *a, **k: None         # 임시 설정이 settings.json 을 덮어쓰지 않게

        result = {}
        runner = self.make_runner(one, self.on_log, self.on_status,
                                  lambda stats: result.__setitem__("stats", stats), lambda: None)
        self._run_stopped = False
        self._inner = runner
        runner.start()
        while runner.is_alive():
            if self.stopped():
                runner.stop()
            runner.join(0.5)
        self._inner = None

        if self._run_stopped and not self.stopped():
            self.on_log("[파티원] 이번 판을 중단했습니다. 마을로 나오면 다음 입장을 다시 기다립니다.")
            self.on_status("중단됨 (던전 안)")
            self._wait_town()
            return

        stats = result.get("stats")
        if stats is not None and getattr(stats, "completed", 0) >= 1:
            self.completed += 1
            self.on_log(f"[파티원] 완료 (이번에 켠 뒤로 {self.completed}판)")
        elif not self.stopped():
            self.failed += 1
            self.on_log("[파티원] 이번 판은 끝까지 돌지 못했습니다.")
        # 마을로 돌아올 때까지 기다린다. 던전 안에서 다음 확인 창을 기다리지 않는다.
        if not self.stopped():
            self._wait_town(300.0)
