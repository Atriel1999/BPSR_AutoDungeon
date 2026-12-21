"""게임 안 패널(오토던전)의 내용과 동작.

패널을 그리는 것은 게임 안의 플러그인이지만, 무엇을 보여주고 버튼이 무슨 뜻인지는
전부 여기서 정한다. 플러그인은 여기서 만든 '모델'을 받아 그대로 그리고, 눌린 것을
'이벤트'로 돌려줄 뿐이다 (stellar_bridge/Plugin.Panel.cs). 그래서 항목이나 버튼을
바꾸는 것은 이 파일만 고치면 되고 게임을 다시 켤 필요가 없다.

    model()            지금 패널에 보여줄 것 (dict -> JSON 으로 플러그인에 보낸다)
    handle(id, value)  패널에서 눌린 것 하나를 처리한다
    tick(pos)          주기적으로 부른다 (녹화 중이면 위치를 넘겨준다)

패널은 일부러 단순하다 (사용자 요청):
  실행 탭 - 던전(지금 시즌 것만), 난이도(노멀/마스터), 횟수, 슈퍼디저트, 공명 인장 자동 구매,
            시작/중지 버튼 하나
            파티원일 때는 그 대신 슈퍼디저트, 공명 인장 자동 구매, 서약, "던전 입장 자동 확인"뿐이고,
            던전을 돌기 시작하면 그 아래에 '중단' 버튼이 나온다
            (던전과 난이도는 파티장이 정하고, 시작도 파티장이 한다)
  녹화 탭 - 웨이포인트 녹화
  공유 탭 - 길드 공유 서버의 웨이포인트 받기, 내 녹화 올리기, 프로그램 업데이트
  웨이포인트 받기 창 - 맵별 목록, 직업별 성공률, 추천 받기 (플러그인의 두 번째 창, "window")
그 밖의 설정(자동전투, 길목 전투, 컷신 스킵 ...)은 settings.json 의 값을 그대로 쓴다.
봇의 로그는 패널에 보여주지 않고 봇 프로그램의 콘솔에만 찍는다.

화면을 다루는 코드와 게임을 다루는 코드를 떼어놓으려고 봇 실행은 make_runner 로
주입받는다. 테스트에서는 가짜를 넣는다.
"""

import os
import uuid
from typing import Callable, List, Optional

from . import oath, routes
from .api import Position
from .dungeons import DUNGEONS
from .recorder import MAX_SPACING, MIN_SPACING, Recorder
from .settings import BotSettings
from .shop import SEAL_CAP

# 하드는 빼고 보여준다. 돌 이유가 없고 시즌 4부터는 난이도 자체가 없어진다.
# (settings/웨이포인트 파일의 값으로는 여전히 유효하다. 고르는 목록에서만 뺀다.)
DIFFICULTIES = ("Normal", "Master")                     # 시즌 3 까지 (하드는 쓸 일이 없어 뺐다)
DIFFICULTIES_S4 = ("Hard", "Master")                    # 시즌 4 부터: 노멀이 없어지고 하드로 합쳐졌다
DIFFICULTY_LABEL = {"Normal": "노멀", "Hard": "하드", "Master": "마스터"}
MASTER_LEVELS = ("1", "6")                               # 시즌 3 까지 보여주던 단계 (1인/2인이 열리는 곳)
MASTER_LEVELS_S4 = tuple(str(i) for i in range(1, 21))   # 시즌 4: 마스터 1~20
SOLO_MASTER_LEVELS = ("1", "6")                          # 1인/2인으로 들어갈 수 있는 단계. 나머지는 3~5인
# 서약 고르기 칸의 선택지. 빈 값 = 고르지 않음.
OATH_CHOICES = ("",) + oath.OATHS


def _season_no(season) -> int:
    try:
        return int(str(season))
    except (TypeError, ValueError):
        return 0


def difficulties_of(season) -> tuple:
    return DIFFICULTIES_S4 if _season_no(season) >= 4 else DIFFICULTIES


def master_levels_of(season) -> tuple:
    return MASTER_LEVELS_S4 if _season_no(season) >= 4 else MASTER_LEVELS


class PanelApp:
    def __init__(self, settings: BotSettings, make_runner: Callable,
                 waypoint_dir: str = "waypoints", say: Callable[[str], None] = lambda s: None,
                 make_member: Optional[Callable] = None):
        self.settings = settings
        self.make_runner = make_runner
        # 파티원용 루프를 만드는 함수 (settings, on_log, on_status) -> 스레드. member.MemberLoop
        self.make_member = make_member
        self.member = None                   # 지금 돌고 있는 파티원 루프
        self.member_status = "대기"
        self.role = None                     # "leader" / "member" / "solo" - 게임에서 읽은 값. 모르면 None
        self.waypoint_dir = waypoint_dir
        self.say = say                       # 한 줄을 바깥(콘솔)에 찍는다
        self.season = settings.season        # 게임이 알려주면 set_season 으로 바뀐다
        self.runner = None
        self.status = "대기"
        self.stats = None
        self.notice = ""                     # 패널에 한 줄로 보여줄 안내 (마지막 것만)
        self.dessert = None                  # (가방의 개수, 효과 켜짐) - 게임에서 읽은 값. 모르면 None
        self.seals: Optional[int] = None     # 공명 인장 개수 - 게임에서 읽은 값. 모르면 None
        self.recorder = Recorder(waypoint_dir)
        self.rec_dungeon = settings.dungeon
        self.rec_difficulty = settings.difficulty
        self.pos: Optional[Position] = None
        # --- 공유 탭 ---
        self.char_name = ""                  # 게임에서 읽은 캐릭터 이름 (올린 사람으로 적힌다)
        self.sh_dungeon = settings.dungeon
        self.sh_difficulty = settings.difficulty
        self.sh_list: Optional[List[dict]] = None    # 서버의 경로 목록. None = 아직 안 불러옴
        self.sh_pick = 0
        self.sh_mine = 0
        self.sh_note = ""
        self.sh_job: Optional[routes.Job] = None
        # --- 웨이포인트 받기 창 ---
        self.my_class: Optional[dict] = None         # 게임에서 읽은 내 직업 (bridge.my_class)
        self.dl_all: Optional[List[dict]] = None     # 서버의 모든 웨이포인트 요약. None = 아직 안 불러옴
        self.dl_key = ""
        self.dl_note = ""
        self.dl_job: Optional[routes.Job] = None
        # --- 프로그램 업데이트 (agent 가 확인하고 적용한다) ---
        self.update_version = ""             # 받을 수 있는 새 버전. 없으면 ""
        self.update_note = ""
        self.want_update = False
        if not settings.device_id:
            settings.device_id = uuid.uuid4().hex
            settings.save()
        self._fix_selection()

    # --- 시즌 ---------------------------------------------------------------

    def set_season(self, season) -> None:
        """게임의 현재 시즌. 그 시즌의 던전만 고를 수 있게 한다."""
        season = str(season)
        if season == self.season:
            return
        self.season = season
        if not any(d.season == season for d in DUNGEONS.values()):
            self.tell(f"시즌 {season}의 던전 정보가 봇에 아직 없습니다. 아는 것 중 최신 시즌을 보여줍니다.")
        self._fix_selection()

    def dungeons(self) -> List:
        """고를 수 있는 던전: 지금 시즌의 것. 그 시즌을 모르면 아는 것 중 최신 시즌."""
        mine = [d for d in DUNGEONS.values() if d.season == self.season]
        if mine:
            return mine
        latest = max(d.season for d in DUNGEONS.values())
        return [d for d in DUNGEONS.values() if d.season == latest]

    # --- 알림 ---------------------------------------------------------------

    def tell(self, text: str) -> None:
        """패널의 안내 줄에 띄우고 콘솔에도 찍는다 (패널이 직접 한 일에 대한 것)."""
        self.notice = str(text)
        self.say(str(text))

    def _on_log(self, text: str) -> None:
        self.say(str(text))                  # 봇의 로그는 콘솔에만

    def _on_status(self, text: str) -> None:
        self.status = text

    def _on_stats(self, stats) -> None:
        self.stats = stats

    def _on_finished(self) -> None:
        self.say("[봇] 실행이 끝났습니다.")

    # --- 파티 역할 -----------------------------------------------------------

    def set_role(self, role: Optional[str]) -> None:
        """게임이 알려준 파티 역할. 잠깐 못 읽은 것(None)으로는 바꾸지 않는다."""
        if role is not None:
            self.role = role

    def is_member(self) -> bool:
        return self.role == "member"

    def member_running(self) -> bool:
        return self.member is not None and self.member.is_alive()

    def member_in_run(self) -> bool:
        """파티원 루프가 지금 던전을 돌고 있는가 (입장을 기다리는 중이 아니라)."""
        return self.member_running() and bool(getattr(self.member, "in_run", lambda: False)())

    def _on_member_status(self, text: str) -> None:
        self.member_status = text

    def _sync_member(self) -> None:
        """파티원 루프를 지금 상태에 맞춘다: 파티원이고 스위치가 켜져 있으면 돌고, 아니면 멈춘다."""
        want = (self.is_member() and self.settings.member_auto_confirm
                and self.make_member is not None
                and not self.recorder.active and not self.running())
        if want and not self.member_running():
            self.member_status = "입장 대기"
            self.member = self.make_member(self.settings, self._on_log, self._on_member_status)
            self.member.start()
        elif not want and self.member_running():
            self.member.stop()

    # --- 상태 ---------------------------------------------------------------

    def running(self) -> bool:
        return self.runner is not None and self.runner.is_alive()

    def has_route(self, file_id: str, difficulty: str) -> bool:
        return routes.has_route(file_id, difficulty, self.waypoint_dir)

    def _diffs(self, file_id: str) -> tuple:
        """그 던전의 시즌에서 고를 수 있는 난이도 (시즌 3까지 노멀/마스터, 시즌 4부터 하드/마스터)."""
        d = DUNGEONS.get(file_id)
        return difficulties_of(d.season if d else self.season)

    def _levels(self, file_id: str) -> tuple:
        """그 던전의 시즌에서 고를 수 있는 마스터 단계."""
        d = DUNGEONS.get(file_id)
        return master_levels_of(d.season if d else self.season)

    def difficulties(self) -> List[str]:
        """지금 고른 던전에서 웨이포인트가 있는 난이도."""
        return [d for d in self._diffs(self.settings.dungeon) if self.has_route(self.settings.dungeon, d)]

    @staticmethod
    def _index(items: List, file_id: str) -> int:
        for i, d in enumerate(items):
            if d.file_id == file_id:
                return i
        return -1

    def _fix_selection(self) -> None:
        """고른 던전/난이도가 지금 고를 수 있는 것이 아니면 고를 수 있는 것으로 옮긴다."""
        s = self.settings
        pool = self.dungeons()
        if self._index(pool, s.dungeon) < 0:
            s.dungeon = pool[0].file_id
        s.season = DUNGEONS[s.dungeon].season
        if self._index(pool, self.rec_dungeon) < 0:
            self.rec_dungeon = s.dungeon
        if self._index(pool, self.sh_dungeon) < 0:
            self.sh_dungeon = s.dungeon
        if self.sh_difficulty not in self._diffs(self.sh_dungeon):
            self.sh_difficulty = self._diffs(self.sh_dungeon)[0]
        have = self.difficulties()
        diffs = self._diffs(s.dungeon)
        if have and s.difficulty not in have:
            s.difficulty = have[0]
        elif not have and s.difficulty not in diffs:
            s.difficulty = diffs[0]
        if s.difficulty == "Master":
            levels = self._levels(s.dungeon)
            if s.master_level not in levels:
                s.master_level = levels[0]
        else:
            s.master_level = None
        rec_diffs = self._diffs(self.rec_dungeon)
        if self.rec_difficulty not in rec_diffs:
            self.rec_difficulty = rec_diffs[0]

    # --- 이벤트 -------------------------------------------------------------

    def handle(self, event_id: str, value: str = "") -> None:
        s = self.settings
        busy = self.running()
        rec = self.recorder
        pool = self.dungeons()

        def index(limit: int) -> Optional[int]:
            try:
                i = int(value)
            except (TypeError, ValueError):
                return None
            return i if 0 <= i < limit else None

        # ----- 파티원 -----
        if event_id == "member_auto":
            s.member_auto_confirm = value == "1"
            s.save()
            self.notice = ""
            self._sync_member()
            return
        if event_id == "treat" and self.is_member():
            s.cheerup_treat = value == "1"
            s.save()
            return
        if event_id == "oath" and self.is_member():
            i = index(len(OATH_CHOICES))
            if i is not None:
                s.oath = OATH_CHOICES[i]
                s.save()
            return
        if event_id == "member_stop":
            # 저절로 시작된 판을 멈춘다. 스위치는 건드리지 않는다 (다음 입장은 다시 받는다).
            if self.member_in_run():
                self.member.stop_run()
                self.tell("이번 판을 중단했습니다. 던전 입장 자동 확인은 켜진 채입니다.")
            return

        # 공명 인장 자동 구매는 판과 판 사이에 settings 를 보고 정하므로, 도는 중에도 바꿀 수 있다.
        if event_id == "seal_shop":
            s.seal_shop = value == "1"
            s.save()
            self.notice = ""
            return

        # ----- 웨이포인트 받기 창 -----
        if event_id.startswith("dl_") or event_id == "win_open":
            self._handle_dl(event_id, index)
            return

        # ----- 공유 -----
        if event_id.startswith("sh_") or event_id == "update":
            self._handle_share(event_id, index)
            return

        # ----- 실행 -----
        if event_id == "toggle":             # 시작/중지 버튼 하나
            if busy:
                self.stop()
            else:
                self.start()
        elif event_id in ("dungeon", "difficulty", "master", "route", "goal", "treat", "oath"):
            if busy:
                self.tell("봇이 도는 중에는 바꿀 수 없습니다. 먼저 중지하세요.")
                return
            if event_id == "dungeon":
                i = index(len(pool))
                if i is not None:
                    s.dungeon = pool[i].file_id
            elif event_id == "difficulty":
                have = self.difficulties()
                i = index(len(have))
                if i is not None:
                    s.difficulty = have[i]
            elif event_id == "master":
                levels = self._levels(s.dungeon)
                i = index(len(levels))
                if i is not None:
                    s.master_level = levels[i]
            elif event_id == "route":
                items = routes.local_routes(s.dungeon, s.difficulty, self.waypoint_dir)
                i = index(len(items))
                if i is not None:
                    routes.choose(s, s.dungeon, s.difficulty, items[i].name)
            elif event_id == "goal" and value.startswith("="):
                # 칸에 직접 적은 값. 0이나 빈 칸, '무제한'은 무제한이다.
                typed = value[1:].strip().replace("회", "").strip()
                if typed in ("", "0") or typed.startswith("무"):
                    s.repeat_limited = False
                else:
                    try:
                        count = int(typed)
                    except ValueError:
                        count = 0
                    if count >= 1:
                        s.repeat_limited, s.repeat_count = True, min(999, count)
                    else:
                        self._fix_selection()
                        self.tell(f"횟수는 숫자로 적어주세요 ('{typed[:20]}' 은 알 수 없습니다).")
                        s.save()
                        return
            elif event_id == "goal":
                # 1 아래로 내리면 무제한, 무제한에서 올리면 1.
                step = 1 if value.startswith("+") else -1
                if not s.repeat_limited:
                    if step > 0:
                        s.repeat_limited, s.repeat_count = True, 1
                elif s.repeat_count + step < 1:
                    s.repeat_limited = False
                else:
                    s.repeat_count = min(999, s.repeat_count + step)
            elif event_id == "treat":
                s.cheerup_treat = value == "1"
            elif event_id == "oath":
                i = index(len(OATH_CHOICES))
                if i is not None:
                    s.oath = OATH_CHOICES[i]
            self._fix_selection()
            self.notice = ""
            s.save()

        # ----- 녹화 -----
        elif event_id == "rec_dungeon":
            i = index(len(pool))
            if i is not None and not rec.active:
                self.rec_dungeon = pool[i].file_id
        elif event_id == "rec_difficulty":
            rec_diffs = self._diffs(self.rec_dungeon)
            i = index(len(rec_diffs))
            if i is not None and not rec.active:
                self.rec_difficulty = rec_diffs[i]
        elif event_id == "rec_auto":
            rec.auto = value == "1"
        elif event_id == "rec_spacing":
            if value.startswith("="):
                try:
                    wanted = float(value[1:].strip())
                except ValueError:
                    self.tell("점 간격은 숫자로 적어주세요.")
                    return
            else:
                wanted = rec.spacing + (0.5 if value.startswith("+") else -0.5)
            rec.spacing = max(MIN_SPACING, min(MAX_SPACING, round(wanted, 1)))
        elif event_id == "rec_start":
            if busy or self.member_running():
                self.tell("봇이 도는 중에는 녹화할 수 없습니다. (파티원이면 '던전 입장 자동 확인'을 끄세요)")
            elif not rec.active:
                self.say(rec.start(self.rec_dungeon, self.rec_difficulty))
                self.tell("녹화 중 - 보스방 입구까지 직접 걸어가세요. "
                          + ("걸으면 자동으로 찍힙니다." if rec.auto
                             else "자동 좌표 찍기가 꺼져 있습니다 - '좌표 찍기'를 누를 때마다 찍힙니다."))
        elif event_id == "rec_add":
            self.tell(rec.add(self.pos))
        elif event_id == "rec_f":
            self.tell(rec.add(self.pos, "f"))
        elif event_id == "rec_undo":
            self.tell(rec.undo())
        elif event_id == "rec_save":
            file_id, difficulty = rec.file_id, rec.difficulty
            ok, msg = rec.save()
            self.tell(msg)
            if ok:
                # 방금 녹화한 것으로 돌게 한다 (받은 경로를 고르고 있었더라도)
                routes.choose(self.settings, file_id, difficulty, routes.key_of(file_id, difficulty) + ".json")
                self.settings.save()
                self._fix_selection()        # 방금 녹화한 난이도를 바로 고를 수 있게
        elif event_id == "rec_cancel":
            if rec.active:
                self.tell(rec.cancel())

    # --- 공유 탭 --------------------------------------------------------------

    def _sh_mine_items(self) -> List[routes.RouteFile]:
        """올릴 수 있는 것: 내가 녹화한 파일 (지금 것과 이전 녹화). 받은 것은 빼고."""
        return [r for r in routes.local_routes(self.sh_dungeon, self.sh_difficulty, self.waypoint_dir)
                if r.kind != "shared"]

    def _sh_done(self, note: str) -> None:
        self.sh_note = note
        self.say("[공유] " + note)

    def _handle_share(self, event_id: str, index) -> None:
        s = self.settings
        pool = self.dungeons()
        job_busy = self.sh_job is not None and self.sh_job.busy
        if event_id == "update":
            if self.update_version:
                self.want_update = True      # agent 가 받아서 적용한다
            return
        if event_id == "sh_dungeon":
            i = index(len(pool))
            if i is not None:
                self.sh_dungeon = pool[i].file_id
                self._fix_selection()
                self.sh_list, self.sh_pick, self.sh_mine = None, 0, 0
        elif event_id == "sh_difficulty":
            diffs = self._diffs(self.sh_dungeon)
            i = index(len(diffs))
            if i is not None:
                self.sh_difficulty = diffs[i]
                self.sh_list, self.sh_pick, self.sh_mine = None, 0, 0
        elif event_id == "sh_pick":
            i = index(len(self.sh_list or []))
            if i is not None:
                self.sh_pick = i
        elif event_id == "sh_mine":
            i = index(len(self._sh_mine_items()))
            if i is not None:
                self.sh_mine = i
        elif job_busy:
            self.sh_note = "서버와 주고받는 중입니다. 잠시 뒤에 다시 누르세요."
        elif event_id == "sh_refresh":
            self._sh_refresh()
        elif event_id == "sh_get":
            items = self.sh_list or []
            if not (0 <= self.sh_pick < len(items)):
                return
            item, fid, diff = items[self.sh_pick], self.sh_dungeon, self.sh_difficulty
            self.sh_note = "받는 중..."

            def got(name, err):
                if err:
                    self._sh_done(f"받지 못했습니다: {err}")
                    return
                # 받은 것으로 바로 돌게 고른다 (실행 탭의 '경로'에서 다시 바꿀 수 있다)
                routes.choose(s, fid, diff, name)
                s.save()
                self._fix_selection()
                self._sh_done(f"{item.get('uploader', '?')} 님의 웨이포인트를 받았습니다. 실행 탭의 '웨이포인트'에 골라 두었습니다.")
            self.sh_job = routes.Job(lambda: routes.download(item, fid, diff, self.waypoint_dir), got)
        elif event_id == "sh_put":
            mine = self._sh_mine_items()
            if not (0 <= self.sh_mine < len(mine)):
                return
            if not self.char_name:
                self.sh_note = "캐릭터 이름을 아직 못 읽었습니다. 게임에 접속한 뒤 다시 누르세요."
                return
            r, fid, diff = mine[self.sh_mine], self.sh_dungeon, self.sh_difficulty
            self.sh_note = "올리는 중..."

            def put(rid, err):
                if err:
                    self._sh_done(f"올리지 못했습니다: {err}")
                    return
                self._sh_refresh(f"올렸습니다. 길드원이 '웨이포인트 받기' 창에서 볼 수 있습니다.")
                self.say(f"[공유] 올렸습니다 (번호 {rid})")
            self.sh_job = routes.Job(
                lambda: routes.upload(r.name, fid, diff, self.char_name, s.device_id, self.waypoint_dir,
                                     self.my_class), put)
        elif event_id == "sh_del":
            items = self.sh_list or []
            if not (0 <= self.sh_pick < len(items)) or not items[self.sh_pick].get("mine"):
                return
            rid = str(items[self.sh_pick]["id"])
            self.sh_note = "지우는 중..."

            def gone(_, err):
                if err:
                    self._sh_done(f"지우지 못했습니다: {err}")
                    return
                self._sh_refresh("서버에서 지웠습니다 (내 PC의 파일은 그대로입니다).")
            self.sh_job = routes.Job(lambda: routes.delete(rid, s.device_id), gone)

    def _sh_refresh(self, after: str = "") -> None:
        fid, diff = self.sh_dungeon, self.sh_difficulty
        self.sh_note = after or "목록을 불러오는 중..."

        def listed(items, err):
            if err:
                self._sh_done(f"목록을 못 불러왔습니다: {err}")
                return
            if (fid, diff) != (self.sh_dungeon, self.sh_difficulty):
                return                       # 그새 다른 던전을 골랐다
            self.sh_list, self.sh_pick = items, 0
            self.sh_note = after or (f"서버에 {len(items)}개 있습니다." if items
                                     else "서버에 아직 올라온 웨이포인트가 없습니다.")
        self.sh_job = routes.Job(lambda: routes.server_list(fid, diff, self.settings.device_id), listed)

    def _sh_item_text(self, item: dict, have: set) -> str:
        date = routes.when(item.get("created", ""))
        who = routes.class_text(item)
        text = (f"{item.get('uploader', '?')}" + (f" · {who}" if who else "") + f" · {date} · 점 {item.get('points', 0)}개 · "
                + routes.rate_text(int(item.get("clears", 0)), int(item.get("fails", 0))))
        if item.get("mine"):
            text += " · 내 것"
        elif str(item.get("id")) in have:
            text += " · 받음"
        return text

    def _share_rows(self) -> List[dict]:
        pool = self.dungeons()
        diffs = self._diffs(self.sh_dungeon)
        busy = self.sh_job is not None and self.sh_job.busy
        local = routes.local_routes(self.sh_dungeon, self.sh_difficulty, self.waypoint_dir)
        have = {r.shared_id for r in local if r.shared_id}
        rows = [
            {"id": "sh_dungeon", "label": "던전", "kind": "dropdown", "enabled": True,
             "options": [d.name_kr for d in pool], "index": self._index(pool, self.sh_dungeon)},
            {"id": "sh_difficulty", "label": "난이도", "kind": "dropdown", "enabled": True,
             "options": [DIFFICULTY_LABEL[d] for d in diffs],
             "index": diffs.index(self.sh_difficulty) if self.sh_difficulty in diffs else 0},
        ]
        items = self.sh_list
        if items:
            pick = self.sh_pick if 0 <= self.sh_pick < len(items) else 0
            rows.append({"id": "sh_pick", "label": "웨이포인트", "kind": "dropdown", "enabled": True,
                         "options": [self._sh_item_text(it, have) for it in items], "index": pick})
            rows.append({"kind": "buttons", "buttons": [
                {"id": "sh_get", "text": "받기", "filled": True, "enabled": not busy},
                {"id": "sh_del", "text": "서버에서 지우기", "enabled": not busy and bool(items[pick].get("mine"))},
                {"id": "sh_refresh", "text": "새로고침", "enabled": not busy}]})
        else:
            rows.append({"label": "웨이포인트", "kind": "text",
                         "text": "목록을 불러오세요" if items is None else "올라온 웨이포인트 없음"})
            rows.append({"id": "sh_refresh", "kind": "button", "text": "목록 불러오기", "filled": True,
                         "enabled": not busy})
        mine = self._sh_mine_items()
        if mine:
            m = self.sh_mine if 0 <= self.sh_mine < len(mine) else 0
            rows.append({"id": "sh_mine", "label": "내 녹화", "kind": "dropdown", "enabled": True,
                         "options": [r.label for r in mine], "index": m})
            rows.append({"id": "sh_put", "kind": "button", "enabled": not busy and not mine[m].shared_id,
                         "text": "이미 올린 녹화" if mine[m].shared_id else
                                 f"올리기 ({self.char_name or '이름 읽는 중'})"})
        else:
            rows.append({"label": "내 녹화", "kind": "text", "text": "이 던전·난이도는 녹화한 것이 없습니다"})
        if self.sh_note:
            rows.append({"kind": "text", "text": self.sh_note[:120]})
        rows.append({"id": "win_open", "kind": "button", "text": "웨이포인트 받기 창 열기 (맵별 목록·추천)"})
        from . import __version__
        if self.update_version:
            rows.append({"id": "update", "kind": "button", "filled": True,
                         "text": f"프로그램 업데이트 v{__version__} → v{self.update_version}"})
        rows.append({"kind": "text", "text": self.update_note or f"프로그램 v{__version__}"})
        return rows

    # --- 웨이포인트 받기 창 -----------------------------------------------------

    def _dl_keys(self) -> List[tuple]:
        """받기 창의 맵 목록: 지금 시즌 던전·난이도 중 서버에 웨이포인트가 있는 것. [(키, 던전, 난이도, 개수)]"""
        count = {}
        for it in self.dl_all or []:
            count[it.get("key", "")] = count.get(it.get("key", ""), 0) + 1
        out = []
        for d in self.dungeons():
            for diff in self._diffs(d.file_id):
                k = routes.key_of(d.file_id, diff)
                if count.get(k):
                    out.append((k, d.file_id, diff, count[k]))
        return out

    def _dl_items(self, key: str) -> List[dict]:
        return [it for it in self.dl_all or [] if it.get("key") == key]

    def _dl_refresh(self, after: str = "") -> None:
        self.dl_note = after or "목록을 불러오는 중..."

        def listed(items, err):
            if err:
                self._dl_done(f"목록을 못 불러왔습니다: {err}")
                return
            self.dl_all = items
            keys = [k[0] for k in self._dl_keys()]
            if self.dl_key not in keys:
                want = routes.key_of(self.settings.dungeon, self.settings.difficulty)
                self.dl_key = want if want in keys else (keys[0] if keys else "")
            self.dl_note = after or f"서버에 웨이포인트 {len(items)}개가 있습니다."
        self.dl_job = routes.Job(lambda: routes.server_all(self.settings.device_id), listed)

    def _dl_done(self, note: str) -> None:
        self.dl_note = note
        self.say("[받기] " + note)

    def _dl_get(self, items: List[dict], what: str) -> None:
        """웨이포인트 여러 개를 차례로 받는다. 받은 것은 그 던전·난이도의 선택으로 정한다
        (단, 지금 '내 녹화'를 고르고 있으면 그대로 둔다)."""
        s = self.settings
        self.dl_note = f"{what} 받는 중..."

        def work():
            got = 0
            for it in items:
                fid, diff = it["key"].rsplit("_", 1)
                name = routes.download(it, fid, diff, self.waypoint_dir)
                cur = routes.chosen(s, fid, diff, self.waypoint_dir)
                if cur is None or cur.kind != "mine" or len(items) == 1:
                    routes.choose(s, fid, diff, name)
                got += 1
            s.save()
            return got

        def done(got, err):
            self._fix_selection()            # 방금 받은 난이도를 실행 탭에서 바로 고를 수 있게
            if err:
                self._dl_done(f"받지 못했습니다: {err}")
            else:
                self._dl_done(f"{what} {got}개를 받았습니다. 실행 탭의 '웨이포인트'에서 고를 수 있습니다."
                              if got else f"{what}: 새로 받을 것이 없습니다 (이미 받았습니다).")
        self.dl_job = routes.Job(work, done)

    def _handle_dl(self, event_id: str, index) -> None:
        busy = self.dl_job is not None and self.dl_job.busy
        if event_id == "win_open":
            if not busy:
                self._dl_refresh()
            return
        if event_id == "dl_map":
            keys = self._dl_keys()
            i = index(len(keys))
            if i is not None:
                self.dl_key = keys[i][0]
            return
        if busy:
            self.dl_note = "서버와 주고받는 중입니다. 잠시 뒤에 다시 누르세요."
            return
        have = self._have_ids()
        if event_id == "dl_refresh":
            self._dl_refresh()
        elif event_id.startswith("dl_get_"):
            rid = event_id[len("dl_get_"):]
            items = [it for it in self.dl_all or [] if str(it.get("id")) == rid]
            if items:
                self._dl_get(items, f"{items[0].get('uploader', '?')} 님의 웨이포인트")
        elif event_id.startswith("dl_del_"):
            rid = event_id[len("dl_del_"):]

            def gone(_, err):
                if err:
                    self._dl_done(f"지우지 못했습니다: {err}")
                else:
                    self._dl_refresh("서버에서 지웠습니다 (내 PC의 파일은 그대로입니다).")
            self.dl_job = routes.Job(lambda: routes.delete(rid, self.settings.device_id), gone)
        elif event_id == "dl_best":
            # 이 맵의 추천 하나
            best = routes.recommend(self._dl_items(self.dl_key), self.my_class)
            if best is not None:
                if str(best.get("id")) in have:
                    routes.choose(self.settings, *best["key"].rsplit("_", 1),
                                  f"{best['key']}@{best['id']}.json")
                    self.settings.save()
                    self.dl_note = "추천 웨이포인트는 이미 받았습니다. 실행 탭에서 그것으로 골라 두었습니다."
                else:
                    self._dl_get([best], "추천 웨이포인트")
        elif event_id == "dl_best_all":
            # 맵마다 추천 하나씩 (이미 받은 것은 빼고)
            picks = []
            for key, _, _, _ in self._dl_keys():
                best = routes.recommend(self._dl_items(key), self.my_class)
                if best is not None and str(best.get("id")) not in have:
                    picks.append(best)
            self._dl_get(picks, "맵별 추천 웨이포인트")

    def _have_ids(self) -> set:
        """이 PC에 이미 받은(또는 내가 올린) 웨이포인트의 서버 번호."""
        out = set()
        for d in self.dungeons():
            for diff in self._diffs(d.file_id):
                out |= {r.shared_id for r in routes.local_routes(d.file_id, diff, self.waypoint_dir) if r.shared_id}
        return out

    def _class_name(self, cls_id: int) -> str:
        names = (self.my_class or {}).get("names", {})
        return names.get(cls_id, (f"직업 {cls_id}", 0))[0] if cls_id else "직업 모름"

    def _rate(self, c: int, f: int) -> str:
        return f"{round(c * 100 / (c + f))}% ({c + f}판)" if c + f else "기록 없음"

    def _dl_rows(self) -> List[dict]:
        keys = self._dl_keys()
        busy = self.dl_job is not None and self.dl_job.busy
        if self.dl_all is None:
            return [{"id": "dl_refresh", "kind": "button", "text": "목록 불러오기", "filled": True,
                     "enabled": not busy}]
        idx = next((i for i, k in enumerate(keys) if k[0] == self.dl_key), 0)
        rows = []
        if keys:
            rows.append({"id": "dl_map", "label": "맵", "kind": "dropdown", "enabled": True, "index": idx,
                         "options": [f"{DUNGEONS[f].name_kr if f in DUNGEONS else f} · "
                                     f"{DIFFICULTY_LABEL.get(d, d)} ({n}개)" for _, f, d, n in keys]})
        rows.append({"kind": "buttons", "buttons": [
            {"id": "dl_best", "text": "이 맵 추천 받기", "filled": True, "enabled": not busy and bool(keys)},
            {"id": "dl_best_all", "text": "모든 맵 추천 받기", "enabled": not busy and bool(keys)},
            {"id": "dl_refresh", "text": "새로고침", "enabled": not busy}]})
        if not keys:
            rows.append({"kind": "text", "text": "지금 시즌 던전의 웨이포인트가 서버에 없습니다."})
            return rows
        items = sorted(self._dl_items(keys[idx][0]), key=lambda it: it.get("created", ""), reverse=True)
        best = routes.recommend(items, self.my_class)
        have = self._have_ids()
        my = self.my_class or {}
        for it in items:
            rid = str(it.get("id"))
            c, f = routes.tally(it)
            head = ("★추천 · " if best is it else "") + f"{it.get('uploader', '?')}"
            who = routes.class_text(it)
            text = (f"{head}" + (f" · {who}" if who else "") + f" · {routes.when(it.get('created', ''))}"
                    f" · 점 {it.get('points', 0)}개 · 전체 {self._rate(c, f)}")
            buttons = [{"id": f"dl_get_{rid}", "text": "받음" if rid in have else "받기",
                        "filled": rid not in have, "enabled": not busy and rid not in have}]
            if it.get("mine"):
                buttons.append({"id": f"dl_del_{rid}", "text": "지우기", "enabled": not busy})
            rows.append({"kind": "entry", "text": text, "buttons": buttons})
            # 직업별 성공률 (내 직업이 먼저)
            parts = []
            stats = sorted(it.get("stats", []), key=lambda s: (s.get("cls_id") != my.get("cls_id"),
                                                                -(s.get("clears", 0) + s.get("fails", 0))))
            for st in stats:
                sc, sf = int(st.get("clears", 0)), int(st.get("fails", 0))
                if sc + sf:
                    mark = "내 직업 " if st.get("cls_id") == my.get("cls_id") else ""
                    parts.append(f"{mark}{self._class_name(int(st.get('cls_id', 0)))} {self._rate(sc, sf)}")
            rows.append({"kind": "text", "text": "    직업별: " + (" · ".join(parts) if parts else "기록 없음")})
        return rows

    def _dl_window(self) -> dict:
        my = self.my_class
        if my:
            role = routes.ROLE_NAME.get(int(my.get("role", 0)), "")
            me = f"내 직업: {my.get('cls', '')}" + (f"({my['spec']})" if my.get("spec") else "") + \
                 (f" · {role}" if role else "")
        else:
            me = "내 직업: 아직 못 읽었습니다 (접속한 뒤 잠시 기다리세요)"
        lines = [me, "추천: 하나뿐이면 그것, 아니면 내 직업 → 같은 역할(탱/딜/힐) → 전체 순으로 "
                     f"{routes.MIN_RUNS}판 이상 돈 것 중 성공률이 가장 높은 것"]
        if self.dl_note:
            lines.append(self.dl_note[:120])
        return {"title": "웨이포인트 받기", "lines": lines, "rows": self._dl_rows()}

    def start(self) -> None:
        if self.running():
            return
        if self.recorder.active:
            self.tell("녹화 중입니다. 저장하거나 취소한 뒤 시작하세요.")
            return
        s = self.settings
        self._fix_selection()
        if not self.has_route(s.dungeon, s.difficulty):
            self.tell("이 던전의 웨이포인트가 없습니다. 받기 창에서 받거나 '녹화' 탭에서 녹화하세요.")
            return
        self.stats = None
        self.notice = ""
        self.say("봇을 시작합니다. 중지는 패널의 버튼 또는 F8.")
        self.runner = self.make_runner(s, self._on_log, self._on_status, self._on_stats,
                                       self._on_finished)
        self.runner.start()

    def stop(self) -> None:
        if self.running():
            self.runner.stop()
            self.tell("중지 요청을 보냈습니다. 진행 중인 동작이 끝나면 멈춥니다.")
        if self.member_running():
            # 파티원 쪽의 '중지'는 스위치를 끄는 것이다. 안 끄면 곧바로 다시 돈다.
            self.settings.member_auto_confirm = False
            self.settings.save()
            self.member.stop()
            self.tell("던전 입장 자동 확인을 껐습니다.")

    def shutdown(self) -> None:
        """봇 프로그램이 끝날 때: 돌던 것을 멈추기만 한다 (스위치 설정은 그대로 둔다)."""
        if self.running():
            self.runner.stop()
        if self.member_running():
            self.member.stop()

    def tick(self, pos: Optional[Position]) -> None:
        """주기적으로 부른다. 녹화 중이면 걸어간 만큼 점을 찍는다."""
        self.pos = pos
        if self.recorder.active:
            note = self.recorder.feed(pos)
            if note:
                self.tell(note)
        if not self.running() and self.status not in ("대기", ""):
            self.status = "대기"
        self._sync_member()

    # --- 모델 ---------------------------------------------------------------

    def model(self) -> dict:
        s = self.settings
        busy = self.running()
        rec = self.recorder
        dungeon = DUNGEONS.get(s.dungeon)
        name = dungeon.name_kr if dungeon else s.dungeon

        if rec.active:
            status, tone = "녹화 중", "warn"
        elif busy:
            status, tone = self.status or "실행 중", "ok"
        else:
            status, tone = "대기", ""

        lines = [self.notice[:120]] if self.notice else []

        if self.is_member():
            # 파티원: 던전도 횟수도 시작 버튼도 없다. 스위치 둘, 그리고 도는 동안의 '중단'.
            if not rec.active:
                if self.member_running():
                    status, tone = self.member_status or "입장 대기", "ok"
                else:
                    status, tone = "대기", ""
            return {
                "title": "파티원",
                "status": status,
                "tone": tone,
                "lines": lines,
                "tabs": [
                    {"name": "실행", "rows": self._member_rows()},
                    {"name": "녹화", "rows": self._record_rows(busy or self.member_running())},
                    {"name": "공유", "rows": self._share_rows()},
                ],
                "log": [],
                "window": self._dl_window(),
            }

        return {
            "title": f"{name} · {s.difficulty_label}",
            "status": status,
            "tone": tone,
            "lines": lines,
            "tabs": [
                {"name": "실행", "rows": self._run_rows(busy)},
                {"name": "녹화", "rows": self._record_rows(busy)},
                {"name": "공유", "rows": self._share_rows()},
            ],
            "log": [],
            "window": self._dl_window(),
        }

    def _member_rows(self) -> List[dict]:
        s = self.settings
        rows = [
            {"kind": "text", "text": "파티장이 오토던전으로 시작한 판만 따라 돕니다."},
            {"id": "treat", "kind": "toggle", "text": self._dessert_text(),
             "on": bool(s.cheerup_treat), "enabled": True},
            self._seal_row(),
            self._oath_row(True),
            # 켜 두면: 파티장이 입장할 때 뜨는 확인을 받아주고, 들어간 던전을 따라 돈다.
            {"id": "member_auto", "kind": "toggle", "text": "던전 입장 자동 확인",
             "on": bool(s.member_auto_confirm), "enabled": True},
        ]
        # 시작 버튼은 없다 (입장을 받으면 저절로 돈다). 그래서 도는 동안에만 멈출 버튼이 나온다.
        # 플러그인 쪽 비상 정지도 같이 건다 ("stop") - 파티장의 '중지'와 같다.
        if self.member_in_run():
            rows.append({"id": "member_stop", "kind": "button", "text": "중단", "filled": True, "stop": True})
        return rows

    def _dungeon_row(self, row_id: str, selected: str, enabled: bool) -> dict:
        pool = self.dungeons()
        return {"id": row_id, "label": "던전", "kind": "dropdown", "enabled": enabled,
                "options": [d.name_kr for d in pool], "index": self._index(pool, selected)}

    def _run_rows(self, busy: bool) -> List[dict]:
        s = self.settings
        have = self.difficulties()
        idle = not busy
        rows = [self._dungeon_row("dungeon", s.dungeon, idle)]
        if have:
            rows.append({"id": "difficulty", "label": "난이도", "kind": "dropdown", "enabled": idle,
                         "options": [DIFFICULTY_LABEL[d] for d in have],
                         "index": have.index(s.difficulty) if s.difficulty in have else -1})
        else:
            rows.append({"label": "난이도", "kind": "text",
                         "text": "웨이포인트가 없습니다 (받기 창에서 받거나 '녹화' 탭에서 녹화)"})
            rows.append({"id": "win_open", "kind": "button", "text": "웨이포인트 받기 창 열기"})
        if have and s.difficulty == "Master":
            levels = self._levels(s.dungeon)
            # 1인/2인으로 못 들어가는 단계는 3~5인 파티여야 들어간다. 고를 때 보이게 적어 둔다.
            rows.append({"id": "master", "label": "단계", "kind": "dropdown", "enabled": idle,
                         "options": [f"{lv}단계" + ("" if lv in SOLO_MASTER_LEVELS else " (3~5인)")
                                     for lv in levels],
                         "index": levels.index(s.master_level)
                         if s.master_level in levels else -1})
        if have:
            # 한 던전·난이도에 경로가 여러 개면 여기서 고른다 (내 녹화, 받은 경로, 이전 녹화)
            items = routes.local_routes(s.dungeon, s.difficulty, self.waypoint_dir)
            cur = routes.chosen(s, s.dungeon, s.difficulty, self.waypoint_dir)
            rows.append({"id": "route", "label": "웨이포인트", "kind": "dropdown", "enabled": idle,
                         "options": [r.label for r in items],
                         "index": items.index(cur) if cur in items else 0})
        # -/+ 로도, 숫자를 직접 적어서도 바꾼다 (0 또는 빈 칸 = 무제한).
        rows.append({"id": "goal", "label": "횟수", "kind": "stepper", "enabled": idle,
                     "editable": True, "suffix": "회" if s.repeat_limited else "",
                     "text": str(s.repeat_count) if s.repeat_limited else "무제한"})
        rows.append({"label": "진행", "kind": "text", "text": self._progress_text(busy)})
        # 가방의 '슈퍼 에너지 디저트' (다음 극한 공간 클리어 보상 3배). 판마다 하나씩 먹는다.
        rows.append({"id": "treat", "kind": "toggle", "text": self._dessert_text(),
                     "on": bool(s.cheerup_treat), "enabled": idle})
        # 공명 인장이 200개(최대)가 되면 판 사이에 엘리트 상점에서 산다 (shop.py). 도는 중에도 켜고 끈다.
        rows.append(self._seal_row())
        rows.append(self._oath_row(idle))
        # 시작/중지는 버튼 하나. 도는 중에는 플러그인 쪽 비상 정지도 같이 건다 ("stop").
        if busy:
            rows.append({"id": "toggle", "kind": "button", "text": "중지", "filled": True, "stop": True})
        else:
            rows.append({"id": "toggle", "kind": "button", "text": "시작", "filled": True,
                         "enabled": bool(have) and not self.recorder.active})
        return rows

    def _oath_row(self, enabled: bool) -> dict:
        """던전 시작 전에 고를 서약 (시즌 4 던전 시작 장치 옆의 기둥 다섯 개)."""
        cur = self.settings.oath or ""
        return {"id": "oath", "label": "서약", "kind": "dropdown", "enabled": enabled,
                "options": [c or oath.NONE_LABEL for c in OATH_CHOICES],
                "index": OATH_CHOICES.index(cur) if cur in OATH_CHOICES else 0}

    def _dessert_text(self) -> str:
        """스위치 옆 글자. 가방에 몇 개 있는지와, 지금 효과가 켜져 있는지를 같이 보여준다.

        '먹었나?'를 여기서 바로 볼 수 있다: 먹으면 '효과 켜짐'이 붙고, 그 판을 깨면 사라진다.
        """
        text = "슈퍼 에너지 디저트 먹기"
        if self.dessert is None:
            return text
        count, active = self.dessert
        if count >= 0:
            text += f" ({count}개)"
        if active:
            text += " · 효과 켜짐"
        return text

    def _seal_row(self) -> dict:
        """공명 인장 자동 구매 스위치 (파티장·혼자·파티원 패널 모두). 도는 중에도 켜고 끈다."""
        return {"id": "seal_shop", "kind": "toggle", "text": self._seal_text(),
                "on": bool(getattr(self.settings, "seal_shop", True)), "enabled": True}

    def _seal_text(self) -> str:
        """스위치 옆 글자. 지금 인장이 몇 개인지 같이 보여준다 (게임에서 못 읽었으면 빼고)."""
        text = "공명 인장 자동 구매"          # 다 차면(SEAL_CAP) 산다 - 옆의 /200 이 그 뜻
        if self.seals is not None and self.seals >= 0:
            text += f" ({self.seals}/{SEAL_CAP})"
        return text

    def _progress_text(self, busy: bool) -> str:
        """몇 판 돌았는지. 끝난 뒤에도 다음에 시작할 때까지 마지막 결과를 보여준다."""
        s = self.settings
        st = self.stats
        done = st.completed if st is not None else 0
        goal = (st.goal if st is not None and (busy or st.attempts) else s.goal)
        text = f"{done} / {goal}회 완료" if goal else f"{done}회 완료 (무제한)"
        if st is not None and st.failed:
            text += f" · 실패 {st.failed}"
        if st is not None and (busy or st.attempts):
            text += f" · {st.elapsed_text}"
        return text

    def _rec_auto_hint(self, recording: bool) -> str:
        """'자동 좌표 찍기' 스위치 바로 아래의 한 줄: 지금 설정이면 점이 어떻게 찍히는가.

        꺼 두면 걸어도 아무것도 안 찍힌다. 무엇을 눌러야 찍히는지가 안 보이면 녹화가
        되고 있는 줄 알고 그냥 걷게 된다.
        """
        rec = self.recorder
        if rec.auto:
            return f"켜짐: 걸으면 {rec.spacing:.1f}마다 자동으로 찍힙니다."
        if recording:
            return "꺼짐: 아래 '좌표 찍기' 버튼을 누를 때마다 지금 서 있는 자리가 찍힙니다."
        return "꺼짐: 녹화를 시작한 뒤 '좌표 찍기' 버튼을 누를 때마다 서 있는 자리가 찍힙니다."

    def _rec_point_row(self, recording: bool) -> dict:
        """스위치 아래 한 줄. 자동이면 점 간격, 아니면 그 자리에 '좌표 찍기' 버튼.

        꺼져 있을 때 점 간격이 보이면 그 간격으로 찍히는 줄 안다 (사용자 지적). 그때는
        간격이 아무 뜻이 없으니, 대신 점을 찍는 버튼을 그 자리에 둔다. 녹화 전에는
        누를 수 없게 보여만 준다.
        """
        rec = self.recorder
        if rec.auto:
            return {"id": "rec_spacing", "label": "점 간격", "kind": "stepper", "editable": True,
                    "text": f"{rec.spacing:.1f}"}
        return {"id": "rec_add", "kind": "button", "text": "좌표 찍기", "filled": True,
                "enabled": recording}

    def _record_rows(self, busy: bool) -> List[dict]:
        rec = self.recorder
        if rec.active:
            dungeon = DUNGEONS.get(rec.file_id)
            name = dungeon.name_kr if dungeon else rec.file_id
            gap = rec.distance_from_last(self.pos)
            marked = sum(1 for p in rec.points if p.get("action") and p.get("action") != "jump")
            jumps = sum(1 for p in rec.points if p.get("action") == "jump")
            where = f" · 마지막 점에서 {gap:.1f}" if gap is not None else ""
            return [
                {"kind": "text", "text": f"{name} · {DIFFICULTY_LABEL.get(rec.difficulty, rec.difficulty)}"},
                {"kind": "text", "text": f"점 {len(rec.points)}개 (F 지점 {marked}개, 점프 {jumps}개){where}"},
                {"id": "rec_auto", "kind": "toggle", "text": "자동 좌표 찍기", "on": rec.auto},
                {"kind": "text", "text": self._rec_auto_hint(True)},
                self._rec_point_row(True),
                # 자동일 때도 손으로 한 점 더 찍을 수 있다. 꺼져 있을 때는 바로 위의 큰 버튼이 그것이다.
                {"kind": "buttons", "buttons": ([{"id": "rec_add", "text": "좌표 찍기"}] if rec.auto else []) + [
                    {"id": "rec_f", "text": "F 지점 추가"},
                    {"id": "rec_undo", "text": "마지막 삭제", "enabled": bool(rec.points)}]},
                # 봇 불러오기: 그 자리에서 2단 점프 -> 부유(Q) 해서 동행 봇들을 불러 모으고, 그 자리를 찍는다
                # (주행 때도 거기서 똑같이 한다). 처리는 agent 가 한다 - 게임에 시켜야 해서.
                {"kind": "buttons", "buttons": [
                    {"id": "rec_callbots", "text": "봇 불러오기", "enabled": not rec.hold_jumps}]},
                {"kind": "buttons", "buttons": [
                    {"id": "rec_save", "text": "저장", "filled": True, "enabled": len(rec.points) >= 2},
                    {"id": "rec_cancel", "text": "취소"}]},
                {"kind": "text", "text": "워프는 알아서 F 워프 지점으로 찍힙니다. 문·장치처럼 "
                                         "워프하지 않는 F는 그 자리에서 'F 지점 추가'. "
                                         "점프하면 뛴 자리가 알아서 점프 지점으로 찍힙니다 (공중에서 한 번 더 눌러도). "
                                         "'봇 불러오기'는 그 자리에서 2단 점프 -> 부유로 봇들을 불러 모읍니다."},
            ]

        options = []
        rec_diffs = self._diffs(self.rec_dungeon)
        for d in rec_diffs:
            # 고를 수 있는 경로 파일이 몇 개인지 (점 개수가 아니라)
            n = len(routes.local_routes(self.rec_dungeon, d, self.waypoint_dir))
            options.append(DIFFICULTY_LABEL[d] + (f" (웨이포인트 {n}개)" if n else " (없음)"))
        return [
            self._dungeon_row("rec_dungeon", self.rec_dungeon, True),
            {"id": "rec_difficulty", "label": "난이도", "kind": "dropdown", "options": options,
             "index": rec_diffs.index(self.rec_difficulty)
             if self.rec_difficulty in rec_diffs else 0},
            {"id": "rec_auto", "kind": "toggle", "text": "자동 좌표 찍기", "on": rec.auto},
            {"kind": "text", "text": self._rec_auto_hint(False)},
            self._rec_point_row(False),
            {"id": "rec_start", "kind": "button", "text": "녹화 시작", "filled": True,
             "enabled": not busy},
            {"kind": "text", "text": "던전 안 시작 지점에서 누르고 보스방 입구까지 걸어가세요. "
                                     "저장하면 기존 파일은 '이전 파일'로 남아 실행 탭의 '웨이포인트'에서 다시 고를 수 있습니다."},
        ]
