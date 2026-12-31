"""웨이포인트 추종.

한 스텝의 흐름:
    현재 좌표 읽기 -> 목표까지의 월드 벡터 -> WASD 조합 -> 짧게 누름
    -> 실제로 얼마나 어느 쪽으로 갔는지 재기 -> 방향 보정 + 막힘 판정

기존 구현과 다른 점: 8방향을 순서대로 돌려가며 찍어보는 게 아니라, 매 스텝
실제 이동 결과로 basis를 보정한다. 시점이 돌아가도 몇 스텝이면 따라붙는다.
"""

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import callbots, eatball
from .game_api import GameSceneAPI
from .bridge import BridgeError, LuaError, MoveBridge, wait_until_walking
from .geometry import Vec2, distance
from .keys import Keyboard
from .orientation import Orientation, calibrate, wait_until_movable
from .waypoints import Route, Waypoint

# '빛을 되짚는 영체' (몬스터 표 700111). 던전에 가끔(주간 5번) 나오고, 잡으면 떨어뜨리는 것을 F 로 주우면
# 클리어 때 추가 보상을 준다 (사용자 설명). 처음 보일 때 게임이 '맞을 수 없음'을 켜 둬서 길목 전투가
# 건너뛰었다 (로그에 10번). 그래서 따로 쫓아가서 잡고 줍는다.
SPIRIT_TEMPLATES = (700111,)
SPIRIT_NAME = "되짚는 영체"


@dataclass
class FollowConfig:
    arrive_radius: float = 1.5      # 이 거리 안이면 도착으로 친다
    step_duration: float = 0.22     # 한 번에 키를 누르고 있는 시간
    settle: float = 0.06            # 좌표 반영 대기
    min_move: float = 0.15          # 이만큼도 안 움직였으면 방향 보정에 안 쓴다
    lookahead: int = 4              # 앞쪽 몇 개까지 건너뛰기를 검사할지
    # 이보다 빠르면(거룡의 발톱 98번 F 비행은 초당 30~50m) 날고 있는 것으로 본다. 그때는 확인 한 번 사이에
    # 5~15m 를 가서 1.5m 반경으로는 지점을 놓친다 -> 놓친 지점으로 뒤돌아 스틱을 꺾다가 떨어졌다
    # (2026-11-22 02:01, 03:21 두 번 다 112~114번에서). 그래서 빠를 때는 도착 반경을 속도에 맞춰 넓히고,
    # 길목 전투로 서거나 '진전 없음' 점프를 하지 않는다.
    # 처음에 10 으로 뒀더니 기둥에서 이속 버프를 받고 땅에서 달리는 속도(초당 10~11m)에도 켜졌다 (실주행 로그,
    # 한 판에 20번 넘게). 땅 위 달리기는 많아야 초당 18m, 비행은 30m 이상이라 그 사이로 둔다.
    fast_speed: float = 20.0
    fast_arrive_sec: float = 0.35   # 빠를 때 도착 반경 = 속도 x 이 시간 (최소 arrive_radius)
    fast_arrive_max: float = 12.0
    stuck_steps: int = 8            # 진전 없이 이만큼 지나면 막힌 것으로 본다
    stuck_progress: float = 0.4     # 이 거리 이상 줄어야 '진전'으로 인정
    max_stuck_rounds: int = 3       # 막힘 복구를 이 횟수까지 시도
    action_pause: float = 0.35      # 웨이포인트 액션 후 대기
    log_interval: float = 2.0       # 진행 로그 최소 간격

    # --- 브리지 이동 (키 입력 없이 플러그인이 걷게 한다) ---
    bridge_step: float = 0.12       # 이동 명령을 다시 보내는 간격. 그 사이에도 계속 걷는다
    bridge_ttl: float = 0.8         # 이만큼 명령이 끊기면 플러그인이 스스로 멈춘다

    # --- 달리기 모드 (브리지 이동 전용) ---
    # 걷는 중에 대시(Shift)를 한 번 누르면 달리기 모드가 되고, 멈출 때까지 유지된다
    # (실측: 초당 4.1 -> 6.0). 지금 달리는 중인지는 게임이 알려주지 않아서 속도로 본다:
    # 움직이고는 있는데 달리기보다 느리면 대시를 한 번 넣는다.
    sprint: bool = True
    sprint_window: float = 0.8      # 이만큼의 시간 동안 간 거리로 속도를 잰다
    sprint_below: float = 4.8       # 이보다 느리면 달리기 모드가 아니다
    sprint_min_speed: float = 2.0   # 이보다 느리면 막혀 있는 것이다 - 벽에 대고 대시하지 않는다
    sprint_retry: float = 2.5       # 대시를 넣은 뒤 이만큼은 다시 넣지 않는다
    sprint_room: float = 8.0        # 멈춰야 할 곳(F 지점, 경로 끝)까지 이만큼은 남아 있어야 넣는다
    # 점프 지점은 멈추는 곳이 아니다 - 오히려 달리기 모드로 뛰어야 녹화 때만큼 멀리 간다 (공중 발판).
    # 다만 대시 자체가 앞으로 튀어 나가므로 점프 지점 바로 앞에서는 넣지 않고, 공중에서도 넣지 않는다.
    # 다음 점프 지점까지 이만큼은 남아 있어야 대시를 넣는다. 4m 였을 때 검은 안개 요새 83번 착지 뒤 87번(8m 앞)
    # 전에 대시가 들어가 대시 도중에 87번 점프가 나가 1.4m 만 뛰고 낙사 (사용자가 화면으로 확인, 2026-12-01).
    sprint_jump_room: float = 9.0
    rejump_short: bool = False      # 짧게 착지하면 물러났다가 다시 뛰기 (오판이 있어 기본 꺼짐)
    sprint_after_jump: float = 1.3  # 뛴 뒤 이만큼(체공 시간)은 대시를 넣지 않는다

    # --- 점프 지점 (녹화할 때 뛴 자리, action "jump") ---
    # 도약 자리에 이만큼 붙으면 뛴다. 도착 반경(1.5)으로는 너무 일찍 뛰어 턱 앞에서 떨어진다.
    jump_radius: float = 0.7
    # 이만큼 안까지 왔다가 다시 멀어지기 시작하면(옆으로 스쳐 지나감) 그 자리에서 바로 뛴다.
    jump_pass_radius: float = 2.0
    # 브리지가 있으면 게임이 매 프레임 보고 그 자리에서 직접 뛴다 (bridge.jump_at). 봇의 확인 간격으로는
    # 달리는 속도에서 지점에 닿아 멈춰 선 뒤에야 뛰어서(달리기가 풀려) 짧게 뛰고 떨어졌다.
    jump_arm_dist: float = 6.0      # 점프 지점이 이만큼 가까워지면 걸어 둔다
    jump_frame_radius: float = 0.5  # 게임이 이 안에 들면 뛴다
    jump_lead: float = 1.5          # 점프 지점이 이만큼 가까우면 이동 목표를 '뛸 방향 너머'로 옮긴다 (공중에서도 스틱 유지)
    pass_through_radius: float = 0.1  # 중간 지점의 이동 목표 반경. 크면 지점마다 멈춰 서서 달리기가 풀린다
    # 중간 지점은 그 지점 자체가 아니라 '이만큼 너머'를 목표로 보낸다. 지점을 향해 똑바로 가면 반경이 작아도
    # 결국 닿아서 플러그인이 세웠다 (공중에서 서면 초당 8m -> 4m 로 떨어졌다, 실측). 도착 판정(1.5m)은 봇이 한다.
    pass_through_lead: float = 2.0
    # 뛴 뒤 '착지할 높이'보다 이만큼 더 내려가면(거리가 모자라 떨어지는 중) 공중에서 한 번 더 뛴다.
    # 착지할 높이는 녹화에서: 점프 지점 뒤 몇 점 중 꼭대기(공중)가 아닌 첫 점의 높이 (12m 안).
    jump_rescue_drop: float = 0.25
    # 게임이 캐릭터를 앞쪽으로 옮겨 놓는 던전 (거울 속의 심판: 발판 뒤 잡몹을 다 잡으면 보스방으로 저절로 간다).
    # 한 번에 teleport_min 이상 튀었고 그 자리가 경로의 뒤쪽 지점 근처면, 그 사이 지점(F 워프 포함)은 건너뛴다.
    teleport_min: float = 20.0
    boss_check_last: int = 15           # 경로 마지막 이만큼의 지점에서는 보스방에 들어왔는지 본다 (boss_arrived)
    warp_goal_wait: float = 180.0
    portal_btn: int = 621101            # 거울 마스터 포탈 F 버튼 (점수가 덜 찬 것으로 읽혀도 이 F 는 누른다)
    portal_hunt_radius: float = 18.0    # 포탈 자리에서 처치 점수가 모자라면 이 안의 적까지 잡으러 간다 (거울 마지막 섬 73~78 이 포탈에서 12m 안, 앞 섬 71 은 19m - 틈 건너로 걸어가지 않게)
    portal_near: float = 25.0           # 처치 점수 워프 지점에서 이 거리 안에 뜬 F 를 포탈로 본다 (지점 기준)   # 워프 지점에서 처치 점수가 다 차기를 기다리는 최대 시간
    teleport_near: float = 8.0

    # --- 워프 지점 (waypoint_actions 중 F를 누르면 순간이동하는 곳) ---
    warp_confirm_timeout: float = 8.0   # 누른 뒤 좌표가 튀기를 기다리는 시간
    warp_min_dist: float = 30.0         # 이만큼 튀면 워프로 인정 (실측 360 이상)
    warp_attempts: int = 3              # 워프가 안 되면 이 횟수까지 다시 누른다

    # --- 길목 전투 ---
    # 보스방까지 가는 길의 몬스터를 잡아야 점수가 쌓이고, 점수가 모자라면
    # 보스를 잡아도 실패 처리된다. 그런데 추종기는 좌표만 보고 계속 걸어서
    # 몬스터를 그냥 지나쳐버린다. 그래서 근처에 살아있는 적이 있으면 멈춘다.
    fight_on_route: bool = True
    fight_radius: float = 15.0      # 이 안에 살아있는 적이 있으면 전투로 본다
    fight_height: float = 6.0       # 높이 차이가 이보다 큰 적(다른 층)은 길목 전투에서 뺀다
    fight_engage_dist: float = 4.0  # 이 거리까지 붙은 뒤에는 자동공격에 맡긴다
    fight_air_wait: float = 3.0     # wait this long for a landing when a leap hides the enemies being fought
    fight_leash: float = 14.0       # 전투 시작 지점에서 이만큼 넘게는 안 쫓는다
    # '빛을 되짚는 영체': 몬스터로 나오는 것은 파티 모두 같이 쫓아가 잡는다. 잡으면 바닥에 떨어지는
    # 아이템(F)은 파티원 중 한 명만 주워도 되므로 파티장(혼자일 때 포함)만 줍는다 (사용자 지정).
    # 파티원 봇은 runner 가 spirit_pick=False 로 넘긴다.
    spirit_hunt: bool = True
    spirit_pick: bool = True
    call_bots: bool = True          # 'callbots' 지점에서 봇 불러오기를 한다 (파티원 봇은 runner 가 끈다)
    spirit_radius: float = 30.0     # '빛을 되짚는 영체'가 이 안에 보이면 쫓아가서 잡는다
    spirit_leash: float = 45.0      # 쫓기 시작한 자리에서 이만큼 넘게는 안 쫓는다
    spirit_timeout: float = 90.0    # 이만큼 쫓아도 못 잡으면 경로로 돌아간다
    spirit_pick_sec: float = 15.0   # 잡은 뒤 떨어진 것(F)을 이만큼 찾는다
    fight_poll: float = 1.2         # 적 목록 조회 간격(초)
    fight_timeout: float = 90.0     # 한 번의 전투를 이만큼까지만 기다린다 (피해가 들어가는 중이면 fight_hard_timeout 까지)
    fight_hard_timeout: float = 240.0
    fight_progress_sec: float = 8.0 # 마지막 피해가 이 안이면 '피해가 들어가는 중'으로 본다
    fight_leash_hit_mult: float = 2.0  # 맞고 있는 적은 fight_leash 의 이 배수까지 쫓는다
    fight_hold_when_hitting: float = 2.0  # 사거리 밖이어도 이 안에 피해가 들어갔으면 걸어가지 않는다 (채널링·차지가 안 끊기게)
    fight_no_damage_sec: float = 8.0  # 붙어 있는데 이만큼 피해가 없으면 자동전투가 꺼진 것으로 본다
    # 붙어 있는 동안 이만큼 지나도 그 적의 HP가 한 번도 안 줄면 '못 때리는 적'으로 보고 이번 주행에서는
    # 무시한다. 시즌 4 거울 속의 심판의 얼음에 갇힌 보스(안티 이매진 보이스)처럼, 몬스터로 잡히지만 아직
    # 싸울 수 없는 것을 향해 계속 가지 않게. (자동전투가 꺼져서 안 맞는 경우는 위의 8초에 먼저 다시 켠다.)
    fight_untouchable_sec: float = 16.0
    # 먼저 잡아야 하는 적 이름(일부). 근처에 있으면 가까운 적보다 먼저 목표로 삼고 더 바짝 붙는다
    # (황폐한 정원 '아직 자라지 않은 환상꽃' - 사용자 지정, 2026-11-24). 던전 설정에서 넘긴다.
    fight_priority: Tuple[str, ...] = ()
    fight_priority_engage: float = 1.5
    # 목표에 붙으러 가는데 이만큼 동안 더 가까워지지 않으면(다른 몹에 둘러싸여 막힘) 그 자리에서 멈춰 자동전투에
    # 맡기고, fight_blocked_hold 뒤에 다시 붙어 본다. 환상꽃 둘레가 몹으로 막히자 꽃으로 가려고 달리기만 했다
    # (사용자 제보, 2026-11-24) - 계속 달리면 공격이 끊긴다.
    fight_blocked_sec: float = 1.0
    fight_blocked_hold: float = 3.0

    # [F] 말풍선 찾기. 프롬프트는 상호작용 사거리 안에서만 뜬다. 도착 반경(1.5)
    # 밖에서 멈췄으면 서서 기다려봐야 안 뜨므로, 지점에 더 붙으면서 찾는다.
    warp_prompt_poll: float = 0.8       # 한 스텝마다 말풍선을 이만큼 본다
    warp_seek_sec: float = 25.0         # 이 시간까지 움직여가며 찾는다
    warp_seek_radius: float = 0.6       # 지점에서 이 거리 안으로 붙는다
    warp_nudge_dist: float = 1.2        # 붙어도 안 뜨면 이 반경으로 주변을 훑는다
    # 이벤트가 끝나야 F 가 나타나는 지점 (황폐한 정원: '파파라 부르기' -> 시련 30~40초 -> 90번에 '만진다' 워프).
    # 훑어도 안 뜨면 그 자리에서 이만큼 더 기다린다. 브리지가 있을 때는 F 키를 그냥 눌러보지 않는다 - 떠 있지
    # 않은 F 는 키로 눌러도 소용없고, 키를 누르면 게임 창이 앞으로 튀어나온다.
    warp_event_wait: float = 90.0
    f_prompt_wait: float = 10.0         # 워프가 아닌 F 지점에서 F 가 뜨기를 기다리는 시간 (날아서 도착하면 늦게 뜬다)
    prompt_near: float = 6.0            # 이 거리 안에 있는 대상의 F 만 누른다 (워프 직후 남아 있는 떠나온 자리의 F 제외)


@dataclass
class FollowResult:
    completed: bool
    last_index: int
    reason: str = ""
    skipped: List[int] = field(default_factory=list)
    fights: int = 0                 # 길목에서 멈춰 처리한 전투 횟수


class Follower:
    def __init__(self, api: GameSceneAPI, kb: Keyboard, orientation: Orientation,
                 route: Route, actions: Optional[Dict[int, str]] = None,
                 config: Optional[FollowConfig] = None, log: Callable = print,
                 warp_waypoints: Iterable[int] = (),
                 wait_prompt: Optional[Callable[[float], bool]] = None,
                 bridge: Optional[MoveBridge] = None,
                 on_no_damage: Optional[Callable[[], None]] = None,
                 warp_goal: Optional[Callable[[], Optional[tuple]]] = None,
                 boss_arrived: Optional[Callable[[], bool]] = None):
        self.api = api
        # 경로 끝 무렵에 '이미 보스방에 들어왔는가'(보스방 컷신, 가까운 보스)를 묻는 함수. True 면 남은 지점을
        # 건너뛰고 완주로 끝낸다 - 거룡의 발톱은 259번 전에 컷신이 나오고, 그 뒤 259번에 닿으려고 17초 동안
        # 뛰고 날다가 건너뛰었다 (2026-12-15 01:12, 그동안 패널은 '주행 중').
        self.boss_arrived = boss_arrived
        self._at_boss = False
        self.kb = kb
        # 있으면 키 대신 이걸로 걷는다 (게임 내 플러그인이 이동 스틱을 직접 민다).
        # 도중에 끊기면 None으로 바꾸고 키 입력으로 돌아간다.
        self.bridge = bridge
        self._bridge_steps = 0
        # 적 옆에 붙어 있는데도 한참 피해가 안 들어가면 부른다 (= 자동전투가 실제로는
        # 꺼져 있다). 러너가 자동전투를 다시 켜는 데 쓴다.
        self.on_no_damage = on_no_damage
        self.orientation = orientation
        self.route = route
        self.actions = {int(k): v for k, v in (actions or {}).items()}
        # 액션이 워프인 지점. 워프 뒤에는 basis가 못 쓰게 되므로 다시 잰다.
        self.warp_waypoints = {int(n) for n in warp_waypoints}
        # [F] 상호작용 프롬프트가 뜰 때까지 기다리는 콜백 (timeout -> 봤으면 True).
        # 없으면 프롬프트 확인 없이 누른다.
        self.wait_prompt = wait_prompt
        self.cfg = config or FollowConfig()
        self.log = log
        self._last_log = 0.0
        self._warp_failed: Optional[int] = None   # 워프 확인에 실패한 지점 번호
        self._last_enemy_poll = 0.0
        self._fights = 0
        self._portal_checked: Tuple[float, bool] = (0.0, False)
        self._names: Dict[str, str] = {}      # 적 id -> 게임이 알려 준 이름 (hit_info)
        self._ignored: Dict[str, str] = {}   # 못 때리는 것으로 본 적 id -> 이름 (이번 주행 동안 무시)
        self._cant_hit_told: set = set()     # '맞을 수 없음'이라 건너뛴다고 이미 알린 적 id
        self._height_hidden: set = set()    # ids the last _enemies_near left out only because of height
        self._priority_ids: Dict[str, str] = {}  # 지금 근처의 '먼저 잡을 적' id -> 이름 (cfg.fight_priority)
        self._priority_told: set = set()     # 먼저 친다고 이미 알린 적 id
        self._prev_f_retried: set = set()    # 앞 F 를 다시 눌러 본 워프 지점 번호 (한 번만)
        self._dive_state: Optional[dict] = None  # 낙하 구간 하강 (방향, 마지막 공격 시각 ...)
        self._spirits_done: set = set()      # 이미 쫓아 본 '빛을 되짚는 영체' id
        self._track: List[Tuple[float, Vec2]] = []    # 최근에 걸어온 (시각, 위치) - 속도 재기용
        self._last_rush = 0.0
        self._last_jump = 0.0
        self._jump_at_broken = False         # 게임 안 점프 걸기가 안 되는 브리지 (예전 방식으로)
        self._flight_of: Optional[int] = None  # 착지 결과를 아직 안 적은 점프 지점 번호
        self._seen_pos: Optional[Vec2] = None   # 직전에 읽은 위치 (게임이 옮겨 놓았는지 보려고)
        self._spd_at: Optional[Tuple[float, Vec2]] = None  # 속도 재기용 직전 (시각, 위치)
        self._speed = 0.0                    # 지금 수평 속도 (초당 m)
        self._fast_told = False
        self._seek_wp: Optional[Waypoint] = None  # 지금 프롬프트를 찾고 있는 워프 지점
        # 처치 점수 (지금, 최대) 를 읽는 함수. 다 차면 게임이 옮겨 주는 던전에서만 있다 (dungeons.warp_goal).
        self.warp_goal = warp_goal
        # 마지막 워프 지점 바로 뒤 인덱스 (거기서부터 보스방). 워프가 경로 끝이면 None.
        self._cur_index = 0
        self._boss_area_from: Optional[int] = None
        nums = [p.number for p in route.points]
        warp_idx = [nums.index(n) for n in self.warp_waypoints if n in nums]
        if warp_idx and max(warp_idx) + 1 < len(nums):
            self._boss_area_from = max(warp_idx) + 1
        self._rushes = 0
        self._scene0 = ""                   # 주행을 시작한 던전의 scene (벗어나면 판을 접는다)
        self._scene_polled = 0.0
        self._scene_off = 0

    # --- 내부 유틸 ----------------------------------------------------------

    def _throttled_log(self, msg: str) -> None:
        now = time.time()
        if now - self._last_log >= self.cfg.log_interval:
            self._last_log = now
            self.log(msg)

    def _start_index(self, pos: Vec2) -> int:
        """현재 위치에서 가장 가까운 웨이포인트부터 시작한다.

        던전 도중에 붙어도 1번부터 되돌아가지 않게 한다.
        단, 중앙 광장으로 여러 번 돌아오는 던전(예: 미망・빛이 흐르는 들판)은
        시작 지점과 귀환 지점이 겹쳐 1번이 아닌 20번·49번 등으로 건너뛸 수 있다.
        1번 근처에 있을 때는 첫 워프 이전 구간에서만 고른다.
        """
        pts = self.route.points
        if not pts:
            return 0
        limit = len(pts)
        if self.warp_waypoints and distance(pos, pts[0].xz) <= 20.0:
            for i, wp in enumerate(pts):
                if wp.number in self.warp_waypoints:
                    limit = i + 1
                    break
        best_i, best_d = 0, float("inf")
        for i in range(limit):
            d = distance(pos, pts[i].xz)
            if d < best_d:
                best_i, best_d = i, d
        return best_i

    def _reached_upto(self, pos: Vec2, index: int, cur_y: Optional[float] = None) -> int:
        """index부터 앞쪽으로, 이미 도달 반경 안에 든 마지막 웨이포인트.

        코너를 크게 돌면서 다음 지점을 스쳐 지나가는 경우를 흡수한다.
        도달한 게 없으면 index - 1을 반환한다.
        """
        pts = self.route.points
        limit = min(index + self.cfg.lookahead, len(pts) - 1)
        if index <= getattr(self, "_strict_until", -1):
            limit = index           # 다시 뛰려고 물러나는 중: 앞 지점을 스쳐도 도착으로 치지 않는다
        furthest = index - 1
        radius = self._arrive_radius()
        for i in range(index, limit + 1):
            wp = pts[i]
            if self._is_jump(wp) or self._is_flow(wp):
                break               # 점프/부유 지점은 그 자리에서 뛰어야 한다: 건너서 도착으로 치지 않는다
            if cur_y is not None and i > 0 and wp.y < pts[i - 1].y - 10.0 and cur_y > wp.y + 4.5:
                break               # 낙하 구간은 아직 다 떨어지지 않았으면 도착으로 치지 않는다
            if distance(pos, wp.xz) <= radius:
                furthest = i
        return furthest

    def _arrive_radius(self) -> float:
        if self._speed < self.cfg.fast_speed:
            return self.cfg.arrive_radius
        return max(self.cfg.arrive_radius, min(self._speed * self.cfg.fast_arrive_sec, self.cfg.fast_arrive_max))

    def _measure_speed(self, pos: Vec2) -> None:
        now = time.time()
        prev, self._spd_at = self._spd_at, (now, pos)
        if prev is None:
            return
        dt = now - prev[0]
        if 0.03 <= dt <= 1.5:
            moved = distance(prev[1], pos)
            # 한 번에 teleport_min(20m) 넘게 튄 것은 순간이동(워프)이지 나는 속도가 아니다 - 속도로 치지 않는다.
            # (예전에는 '초당 35m 넘으면 0'으로 거르다 거룡 98번 비행(초당 30~50m)까지 걸러 빠를 때 처리가 꺼졌다.)
            self._speed = 0.0 if moved >= self.cfg.teleport_min else moved / dt
        elif dt > 1.5:
            self._speed = 0.0

    @property
    def _flying_fast(self) -> bool:
        return self._speed >= self.cfg.fast_speed

    def _is_jump(self, wp: Waypoint) -> bool:
        return self.actions.get(wp.number) == "jump"

    def _is_flow(self, wp: Waypoint) -> bool:
        return self.actions.get(wp.number) == "flow"

    def _jump_now(self, index: int) -> None:
        """점프 지점에서: 다음 지점 쪽으로 계속 걸으면서 뛴다 (멈춰 서서 뛰면 턱을 못 넘는다)."""
        pts = self.route.points
        wp = pts[index]
        nxt = pts[index + 1] if index + 1 < len(pts) else None
        if self.bridge is not None and nxt is not None:
            try:
                self.bridge.move(nxt.x, nxt.z, radius=self.cfg.arrive_radius * 0.5, ttl=self.cfg.bridge_ttl)
            except BridgeError:
                pass
        if self._is_flow(wp):
            self.log(f"  [{wp.number}번] 부유 (2단 점프 -> Q)")
            self._jump()
            time.sleep(0.28)
            self._jump()
            time.sleep(0.22)
            if self.bridge is not None:
                try:
                    self.bridge.flow_start()
                    return
                except (BridgeError, LuaError):
                    pass
            self.kb.tap("q", duration=0.08)
            return
        self.log(f"  [{wp.number}번] 점프")
        self._jump()

    def _do_action(self, wp: Waypoint,
                   should_stop: Callable[[], bool] = lambda: False) -> None:
        key = self.actions.get(wp.number)
        if not key or key in ("jump", "flow"):
            return                  # 점프/부유는 _goto 가 그 자리에서 이미 했다
        if wp.number in self.warp_waypoints:
            self._warp_action(wp, key, should_stop)
            return
        if key == "callbots":
            # 녹화 때 '봇 불러오기'를 누른 자리: 2단 점프 -> 부유로 동행 봇들을 불러온다 (파티장·혼자일 때만).
            if not self.cfg.call_bots or self.bridge is None:
                return
            self._release()
            self.log(f"  [{wp.number}번] 봇 불러오기 (2단 점프 -> 부유, 키 입력 없음)")
            callbots.call_bots(self.bridge, self.log, should_stop)
            return
        if key == "eatball":
            # 검은 안개 요새 '이매진 조각 회수하기': 바로 앞 지점의 F 로 이벤트를 켠 뒤, 노란 공을 점프로 오르내리며 먹는다.
            if self.bridge is None:
                return
            self._release()
            pts = self.route.points
            idx = next((i for i, p in enumerate(pts) if p.number == wp.number), -1)
            nxt = pts[idx + 1] if 0 <= idx < len(pts) - 1 else None
            eatball.collect(self.bridge, self.log, should_stop,
                            exit_to=(nxt.x, nxt.y, nxt.z) if nxt is not None else None)
            return
        if key == "f" and self._prompts_readable():
            # 날아서 도착하면 F 가 1~2초 늦게 뜬다 (황폐한 정원 83번 '파파라 부르기': 도착 2초 뒤). 예전에는
            # 도착하자마자 브리지로 시켰다가 F 가 없다고 하면 키로 눌렀다 - 아무 일도 안 일어나고 게임 창만
            # 앞으로 튀어나왔고, 그 뒤 90번 워프가 영영 안 열려 판이 실패했다.
            self._release()
            if self._prompt_wait(self.cfg.f_prompt_wait):
                self.log(f"  [{wp.number}번] 액션 '{key}' 실행")
                self._tap_action(key, allow_key=False)
            else:
                self.log(f"  [{wp.number}번] {self.cfg.f_prompt_wait:.0f}초 기다려도 F 가 안 떠서 건너뜁니다 "
                         "(키는 누르지 않습니다)")
            return
        self.log(f"  [{wp.number}번] 액션 '{key}' 실행")
        self._tap_action(key)

    def _prompts_readable(self) -> bool:
        """게임에서 F 목록을 직접 읽을 수 있는가 (브리지가 있고 응답한다)."""
        if self.bridge is None or self.wait_prompt is None:
            return False
        try:
            self.bridge.interactions()
            return True
        except (BridgeError, LuaError):
            return False

    def _tap_action(self, key: str, allow_bridge: bool = True, allow_key: bool = True) -> None:
        """웨이포인트 액션을 실행한다.

        F(상호작용)는 브리지가 있으면 키를 누르지 않고 게임에 직접 시킨다 — 창이
        포커스를 잃어도 먹는다. 브리지가 없거나, 실행할 프롬프트가 없다고 하면
        키를 누른다 (allow_key=False 면 누르지 않는다 - 키는 게임 창을 앞으로 끌어온다).

        allow_bridge=False 는 '이번엔 무조건 키로' 다. 브리지로 시켰는데 결과가
        안 나왔을 때의 마지막 재시도용이다.
        """
        self._release()
        time.sleep(0.15)
        if not (allow_bridge and key == "f" and self._interact()):
            if allow_key:
                self.kb.tap(key, duration=0.08)
            else:
                self.log("  F 가 떠 있지 않아 누르지 않습니다")
        time.sleep(self.cfg.action_pause)

    def _interact(self) -> bool:
        """브리지로 상호작용을 실행한다. 실행했으면 True, 키로 눌러야 하면 False.

        내 근처의 F 만 누른다 (_near_prompt). 예전에는 '조건이 맞는 첫 항목'을 눌러서, 워프 직후 목록에
        잠깐 남아 있던 떠나온 자리의 F 를 누르기도 했다 (황폐한 정원 73번 '윌다 부르기'가 안 눌려 76번
        '만진다'가 끝내 안 뜸 - 2026-11-24 06:35 실패).
        """
        if self.bridge is None:
            return False
        try:
            p = self._near_prompt()
            if p is None:
                return False
            if self.bridge.interact(int(p["uuid"])):
                self.log(f"  상호작용 실행 (브리지, 키 입력 없음, 버튼 {p.get('btn')})")
                return True
        except (BridgeError, LuaError) as e:
            self.log(f"  [브리지] 상호작용 호출 실패, 키로 누릅니다: {e}")
        return False

    def _near_prompt(self) -> Optional[dict]:
        """조건이 맞는 F 중 나에게 가장 가까운 것 (prompt_near 안). 대상 위치를 모르는 F 는 가까운 것으로 본다.

        BridgeError / LuaError 는 그대로 올린다 (부르는 쪽이 '못 읽음'으로 처리)."""
        cur = self.api.position_or_last() if self.api is not None else None
        best: Optional[Tuple[float, dict]] = None
        for p in self.bridge.interactions():
            if not p.get("cond"):
                continue
            if p.get("x") is None or cur is None:
                d = 0.0
            else:
                d = distance(cur.xz, Vec2(float(p["x"]), float(p["z"])))
            if d > self.cfg.prompt_near:
                continue
            if best is None or d < best[0]:
                best = (d, p)
        return best[1] if best is not None else None

    def _prompt_wait(self, timeout: float) -> bool:
        """내 근처에 누를 수 있는 F 가 뜰 때까지 기다린다. 떴으면 True.

        브리지로 F 목록을 못 읽으면 runner 가 준 wait_prompt(그림 인식 등)로 기다린다."""
        if self.bridge is not None:
            end = time.time() + timeout
            try:
                while True:
                    if self._near_prompt() is not None:
                        return True
                    if time.time() >= end:
                        return False
                    time.sleep(0.15)
            except (BridgeError, LuaError):
                pass
        return self.wait_prompt(timeout) if self.wait_prompt is not None else False

    # --- 길목 전투 ----------------------------------------------------------

    def _enemies_near(self, pos: Vec2) -> list:
        """근처의 살아있는 적. API가 없거나 못 읽으면 빈 리스트."""
        if self.api is None:
            return []
        try:
            found = self.api.nearby_enemies(pos, self.cfg.fight_radius)
        except Exception:
            return []
        # '빛을 되짚는 영체'는 길목 전투로 다루지 않는다 - 파티장은 _hunt_spirit_near 가 따로 쫓고,
        # 파티원은 아예 상관하지 않는다 (줍는 것은 파티에서 한 명이면 된다).
        found = [e for e in found if e.id not in self._ignored and not self._is_spirit(e)]
        # 다른 층의 적은 뺀다. 거리는 수평으로만 재서, 검은 안개 요새 42번(빛기둥으로 올라간 윗층, 높이 262)에서
        # 바로 아래층(241)의 적에게 붙어 HP 100% 그대로 30초 넘게 서 있었다 (2026-12-01 02:13).
        me = self.api.position_or_last() if self.api is not None else None
        self._height_hidden = set()
        if me is not None:
            self._height_hidden = {e.id for e in found
                                   if abs(float(e.pos.y) - float(me.y)) > self.cfg.fight_height}
            found = [e for e in found if abs(float(e.pos.y) - float(me.y)) <= self.cfg.fight_height]
        # 게임이 '맞을 수 없음'을 켜 둔 적(얼음에 갇힌 보스 등)은 목표로 삼지 않는다.
        info = getattr(self.api, "hit_info", None)
        flags: Dict[str, Tuple[bool, str]] = {}
        if found and info is not None:
            try:
                flags = info(found)
            except Exception:
                flags = {}
            keep = []
            for e in found:
                cant, name = flags.get(e.id, (False, ""))
                if name:
                    self._names[e.id] = name
                if not cant:
                    keep.append(e)
                    continue
                if e.id not in self._cant_hit_told:
                    self._cant_hit_told.add(e.id)
                    self.log(f"  [전투] '{name or e.name or '이름 모름'}'은 지금 맞을 수 없는 상태(게임 표시)라 "
                             "싸우러 가지 않습니다.")
            found = keep
        # 먼저 잡아야 하는 적(cfg.fight_priority)을 앞으로 (그 안에서는 가까운 순서 그대로).
        self._priority_ids = {}
        if found and self.cfg.fight_priority:
            for e in found:
                name = (flags.get(e.id, (False, ""))[1] or getattr(e, "name", "") or "")
                if any(p in name for p in self.cfg.fight_priority):
                    self._priority_ids[e.id] = name
            if self._priority_ids:
                found = sorted(found, key=lambda e: e.id not in self._priority_ids)
        return found

    def _maybe_fight(self, pos: Vec2, should_stop: Callable[[], bool],
                     force: bool = False) -> bool:
        """근처에 적이 있으면 멈춰서 처리한다. 싸웠으면 True.

        force=True면 조회 간격을 무시하고 지금 확인한다 (막힘 판정 직전 등).
        """
        if not self.cfg.fight_on_route or self.api is None:
            return False
        if self._boss_area_from is not None and self._cur_index >= self._boss_area_from:
            # 마지막 워프 뒤 = 보스방이다. 여기서 길목 전투로 보스를 잡기 시작하면 '주행 중'인 채로 싸우게 되고
            # (보스전 처리 - 패턴 피하기, 클리어 확인, 나가기 - 가 시작되지 않는다), 90초 뒤 그냥 지나간다.
            # 거울 속의 심판에서 실제로 그랬다. 보스방에서는 걷기만 하고 싸움은 보스전 단계에 맡긴다.
            return False
        now = time.time()
        if not force and now - self._last_enemy_poll < self.cfg.fight_poll:
            return False
        self._last_enemy_poll = now
        if self._goal_full():
            return False        # 처치 점수가 다 찼다 - 남은 적은 잡을 필요 없다 (포탈 F 만 누르면 된다)

        if self._hunt_spirit_near(pos, should_stop):
            return True
        enemies = self._enemies_near(pos)
        if not enemies:
            return False
        return self._fight(pos, enemies, should_stop)

    # --- 빛을 되짚는 영체 ---------------------------------------------------

    @staticmethod
    def _is_spirit(e) -> bool:
        return getattr(e, "template_id", 0) in SPIRIT_TEMPLATES or SPIRIT_NAME in (getattr(e, "name", "") or "")

    def _prompt_ids(self) -> Dict[int, dict]:
        if self.bridge is None:
            return {}
        try:
            return {int(p["uuid"]): p for p in self.bridge.interactions()}
        except (BridgeError, LuaError):
            return {}

    def _hunt_spirit_near(self, pos: Vec2, should_stop: Callable[[], bool]) -> bool:
        """근처에 '빛을 되짚는 영체'가 있으면 쫓아가서 잡고, 떨어진 것을 F 로 줍는다. 쫓았으면 True."""
        if not self.cfg.spirit_hunt:
            return False
        try:
            near = self.api.nearby_enemies(pos, self.cfg.spirit_radius)
        except Exception:
            return False
        sp = next((e for e in near if self._is_spirit(e) and e.id not in self._spirits_done), None)
        if sp is None:
            return False
        self._spirits_done.add(sp.id)
        self._hunt_spirit(sp, should_stop)
        return True

    def _spirit_flags(self, e) -> Tuple[bool, str]:
        info = getattr(self.api, "hit_info", None)
        if info is None:
            return False, ""
        try:
            return info([e]).get(e.id, (False, ""))
        except Exception:
            return False, ""

    def _hunt_spirit(self, sp, should_stop: Callable[[], bool]) -> None:
        self._release()
        cur = self.api.position_or_last()
        origin = cur.xz if cur is not None else sp.pos.xz
        self.log(f"  [영체] '빛을 되짚는 영체'가 보입니다 ({distance(origin, sp.pos.xz):.0f}m) - 잡으러 갑니다 "
                 + ("(잡으면 떨어지는 것을 F 로 줍습니다)" if self.cfg.spirit_pick
                    else "(파티원 - 같이 잡기만 하고, 떨어진 것은 파티장이 줍습니다)"))
        before = self._prompt_ids() if self.cfg.spirit_pick else {}
        last, last_state, gone = sp, None, False
        started = time.time()
        while time.time() - started < self.cfg.spirit_timeout:
            if should_stop():
                return
            cur = self.api.position_or_last()
            try:
                now_seen = [e for e in self.api.enemies() if e.id == sp.id]
            except Exception:
                now_seen = [last]
            if not now_seen or now_seen[0].hp <= 0:
                gone = True
                break
            last = now_seen[0]
            cant, _ = self._spirit_flags(last)
            hp_pct = 100.0 * last.hp / max(last.max_hp, 1)
            dist = distance(cur.xz, last.pos.xz) if cur is not None else 0.0
            state = (cant, int(hp_pct // 10))
            if state != last_state:
                last_state = state
                self.log(f"  [영체] HP {hp_pct:.0f}% / 맞을 수 없음 표시 {'켜짐' if cant else '꺼짐'} / "
                         f"거리 {dist:.1f}m ({time.time() - started:.0f}초)")
            if distance(origin, last.pos.xz) > self.cfg.spirit_leash:
                self.log(f"  [영체] 너무 멀리 달아났습니다 ({distance(origin, last.pos.xz):.0f}m) - 놓아주고 경로로 돌아갑니다")
                return
            if cur is not None and dist > 2.0:
                self._step_toward(cur.xz, last.pos.xz, radius=1.5)
            elif self.bridge is not None:
                self.bridge.stop()
            time.sleep(0.3)
        if not gone:
            self.log(f"  [영체] {self.cfg.spirit_timeout:.0f}초 동안 못 잡았습니다 (HP {100.0 * last.hp / max(last.max_hp, 1):.0f}%)"
                     " - 경로로 돌아갑니다")
            return
        low = last.hp <= 0.3 * max(last.max_hp, 1)
        if not self.cfg.spirit_pick:
            self.log(f"  [영체] {'잡았습니다' if low else '사라졌습니다'} (마지막 HP "
                     f"{100.0 * last.hp / max(last.max_hp, 1):.0f}%) - 줍는 것은 파티장이 합니다. 경로로 돌아갑니다")
            return
        self.log(f"  [영체] {'잡았습니다' if low else '사라졌습니다'} (마지막 HP "
                 f"{100.0 * last.hp / max(last.max_hp, 1):.0f}%) - 떨어진 것을 찾습니다")
        self._pick_spirit_drop(last.pos.xz, before, should_stop)

    def _pick_spirit_drop(self, where: Vec2, before: Dict[int, dict], should_stop: Callable[[], bool]) -> None:
        """영체가 죽은 자리로 가서, 그 뒤에 새로 뜬 F 를 누른다 (떨어진 것을 줍는다)."""
        if self.bridge is None:
            self.log("  [영체] 브리지가 없어 줍지 못합니다")
            return
        picked = 0
        started = time.time()
        while time.time() - started < self.cfg.spirit_pick_sec and not should_stop():
            cur = self.api.position_or_last()
            if cur is not None and distance(cur.xz, where) > 1.0:
                self._step_toward(cur.xz, where, radius=0.8)
            elif self.bridge is not None:
                self.bridge.stop()
            for uuid, p in self._prompt_ids().items():
                if uuid in before or not p.get("cond", True):
                    continue
                before[uuid] = p
                self.log(f"  [영체] F 가 떴습니다 (버튼 {p.get('btn')}, 상호작용 {p.get('cfg')}) - 줍습니다")
                try:
                    if self.bridge.interact(uuid):
                        picked += 1
                        started = max(started, time.time() - self.cfg.spirit_pick_sec + 3.0)   # 더 있으면 3초 더 본다
                except (BridgeError, LuaError) as e:
                    self.log(f"  [영체] 줍기 실패: {e}")
            time.sleep(0.3)
        if self.bridge is not None:
            self.bridge.stop()
        if picked:
            self.log(f"  [영체] {picked}개 주웠습니다 - 경로로 돌아갑니다")
        else:
            self.log(f"  [영체] {self.cfg.spirit_pick_sec:.0f}초 동안 새 F 가 안 떴습니다 - 경로로 돌아갑니다")

    def _fight(self, start: Vec2, enemies: list,
               should_stop: Callable[[], bool]) -> bool:
        """근처 적이 다 죽을 때까지 붙어서 기다린다.

        자동공격(H)은 켜져 있지만 사거리 안에 있어야 걸린다. 그래서 가장 가까운
        적까지 걸어가 붙고, 붙은 뒤에는 가만히 둔다 — 계속 걸으면 오히려
        공격이 끊긴다.

        전투 시작 지점에서 fight_leash 이상은 쫓지 않는다. 돌아다니는 몬스터를
        따라가다 경로를 통째로 이탈하는 것을 막는다.
        """
        self._release()
        self._fights += 1
        d0 = distance(start, enemies[0].pos.xz)
        self.log(f"  [전투] 근처에 적 {len(enemies)}마리 "
                 f"(가장 가까운 것 {d0:.1f}) - 멈춰서 처리합니다")

        deadline = time.time() + self.cfg.fight_timeout
        # 피해가 계속 들어가는 중이면 fight_timeout 이 지나도 그만두지 않는다 (fight_hard_timeout 까지).
        # 2026-12-26 황폐한 정원 마스터: 혼자 남은 튼튼한 적을 90초 치다가 HP 1%·3%에서 '그냥 지나갑니다'로 버렸다.
        # 채널링·차지 스킬은 그 자리에 서서 모으는 동안 적이 걸어 나가 피해가 느리게 들어간다 (지인 제보).
        hard_deadline = time.time() + max(self.cfg.fight_hard_timeout, self.cfg.fight_timeout)
        extend_told = False
        hit_at = 0.0                        # 실제로 피해가 들어간 마지막 시각 (last_damage 와 달리 시작 시각으로 채우지 않는다)
        # 자동전투가 실제로 돌고 있는지는 결과로만 알 수 있다: 붙어 있는데 적의 HP가
        # 전혀 안 줄면 안 때리고 있는 것이다.
        lowest: Dict[str, int] = {}         # 적별로 지금까지 본 가장 낮은 HP
        in_range_since: Optional[float] = None
        last_damage = time.time()
        kicked = False
        # 지금 붙어 있는 목표 하나: (id, 붙은 시각, 그때의 HP). 그 적만의 피해를 본다
        # (옆의 다른 적이 맞는 것은 이 적이 맞는다는 뜻이 아니다).
        held: Optional[Tuple[str, float, int]] = None
        # 붙으러 가는 중의 진척: (목표 id, 지금까지 가장 가까웠던 거리, 그 시각). 막혔으면 (id, 이 시각까지 멈춰서 싸움).
        approach: Optional[Tuple[str, float, float]] = None
        blocked: Optional[Tuple[str, float]] = None
        blocked_told: set = set()
        leash_told: set = set()
        seen = {e.id for e in enemies}      # every enemy this fight has counted
        air_since: Optional[float] = None
        while True:
            if time.time() >= deadline:
                if time.time() < hard_deadline and time.time() - hit_at <= self.cfg.fight_progress_sec:
                    if not extend_told:
                        extend_told = True
                        self.log(f"  [전투] {self.cfg.fight_timeout:.0f}초가 지났지만 피해가 계속 들어가고 있어 더 싸웁니다 "
                                 f"(최대 {self.cfg.fight_hard_timeout:.0f}초)")
                else:
                    break
            if should_stop():
                return True
            if self._goal_full():
                self.log("  [전투] 처치 점수가 다 찼습니다 - 싸움을 그만두고 포탈로 갑니다")
                return True
            if self._portal_up():
                # 거울 마스터: 포탈이 떴다 = 처치 점수가 다 찼다 (사용자). 그런데 포탈 직전 섬에서 봇이 HP 100% 그대로인
                # 대상에 16초씩 붙어 있었다 (지인 로그 6판 모두 포탈 직전, 내 로그 03:14 - 사용자: 포탈을 적 취급).
                # 포탈 F 가 보이면 더 싸울 이유가 없다 - 싸움을 그만두고, 남은 대상은 이번 주행에서 뺀다.
                skipped = []
                try:
                    for e in self._enemies_near(self.api.position_or_last().xz):
                        self._ignored[e.id] = "포탈이 뜬 뒤 남은 대상"
                        skipped.append(f"{self._names.get(e.id) or '이름 없음'}(템플릿 {getattr(e, 'template_id', 0)}, "
                                       f"HP {100.0 * e.hp / max(e.max_hp, 1):.0f}%)")
                except Exception:
                    pass
                more = f" (남은 대상 {len(skipped)}개는 이번 주행에서 뺌: {', '.join(skipped)})" if skipped else ""
                self.log(f"  [전투] 포탈 F 가 떴습니다 - 싸움을 그만두고 포탈로 갑니다{more}")
                return True

            cur = self.api.position_or_last()
            if cur is None:
                time.sleep(0.5)
                continue

            left = self._enemies_near(cur.xz)
            if not left and seen & self._height_hidden:
                # Leaping skills (Wind Knight) lift the character 6-8 m, past fight_height, so the enemies right
                # below looked like another floor and the fight ended with 7 of them alive (2027-01-01 04:43:52).
                # Stand still until the landing and count again. Still hidden after that: really another floor.
                if air_since is None:
                    air_since = time.time()
                if time.time() - air_since < self.cfg.fight_air_wait:
                    if self.bridge is not None:
                        self.bridge.stop()
                    time.sleep(0.2)
                    continue
            if left:
                air_since = None
                seen.update(e.id for e in left)
            if not left:
                self.log(f"  [전투] 정리 완료 ({self._fights}번째)")
                return True

            # 누군가의 HP가 줄었거나, 보던 적이 사라졌으면(= 죽었으면) 피해가 들어간 것이다.
            alive = {e.id for e in left}
            if any(i not in alive for i in lowest):
                last_damage = hit_at = time.time()
            for e in left:
                if e.id in lowest and e.hp < lowest[e.id]:
                    last_damage = hit_at = time.time()
                lowest[e.id] = min(e.hp, lowest.get(e.id, e.hp))
            lowest = {i: hp for i, hp in lowest.items() if i in alive}

            target = left[0]
            dist = distance(cur.xz, target.pos.xz)
            hp_pct = 100.0 * target.hp / max(target.max_hp, 1)
            if held is not None and (held[0] != target.id or target.hp < held[2]):
                held = None                 # 목표가 바뀌었거나, 맞고 있다
            priority = target.id in self._priority_ids
            if priority and target.id not in self._priority_told:
                self._priority_told.add(target.id)
                self.log(f"  [전투] '{self._priority_ids[target.id]}'을 먼저 칩니다 (거리 {dist:.1f})")
            self._throttled_log(f"  [전투] 남은 적 {len(left)}마리 / "
                                f"목표 거리 {dist:.1f} HP {hp_pct:.0f}%")

            engage = self.cfg.fight_priority_engage if priority else self.cfg.fight_engage_dist
            now = time.time()
            stuck_here = False
            if dist > engage:
                if blocked is not None and blocked[0] == target.id and now < blocked[1]:
                    stuck_here = True           # 막혀서 이 자리에서 싸우는 중 - 잠시 뒤 다시 붙어 본다
                elif approach is None or approach[0] != target.id or dist < approach[1] - 0.3:
                    approach = (target.id, dist, now)
                elif now - approach[2] >= self.cfg.fight_blocked_sec:
                    stuck_here = True
                    blocked = (target.id, now + self.cfg.fight_blocked_hold)
                    approach = None
                    if target.id not in blocked_told:
                        blocked_told.add(target.id)
                        name = self._priority_ids.get(target.id) or getattr(target, "name", "") or "목표"
                        self.log(f"  [전투] 다른 적에 막혀 '{name}'에 더 못 붙습니다 ({dist:.1f}m) - "
                                 f"그 자리에서 싸우고 {self.cfg.fight_blocked_hold:.0f}초 뒤 다시 붙어 봅니다")
            if stuck_here:
                # 막힌 자리에서 멈춰 자동전투에 맡긴다. 이 목표가 안 맞는 것은 막혀서이지 못 때리는 적이라서가
                # 아니므로 '못 때리는 적' 시계(held)는 돌리지 않는다.
                if self.bridge is not None:
                    self.bridge.stop()
                held = None
                if in_range_since is None:
                    in_range_since = now
                time.sleep(0.5)
                continue
            if dist > engage and now - hit_at <= self.cfg.fight_hold_when_hitting:
                # 사거리 밖이어도 방금 피해가 들어갔으면 지금 자리에서 맞히고 있는 것이다 (원거리·채널링·차지).
                # 여기서 걸어가면 모으던 스킬이 끊긴다 - 멈춰서 둔다. 피해가 멈추면 다시 붙으러 간다.
                if self.bridge is not None:
                    self.bridge.stop()
                approach = None
                time.sleep(0.5)
                continue
            if dist > engage:
                away = distance(cur.xz, start)
                hitting = time.time() - hit_at <= self.cfg.fight_progress_sec
                if away >= self.cfg.fight_leash * (self.cfg.fight_leash_hit_mult if hitting else 1.0):
                    self.log("  [전투] 너무 멀리 왔습니다. 더 쫓지 않고 경로로 돌아갑니다.")
                    return True
                if away >= self.cfg.fight_leash and target.id not in leash_told:
                    leash_told.add(target.id)
                    self.log(f"  [전투] 전투 자리에서 {away:.0f}m 왔지만 이 적은 맞고 있어서 조금 더 쫓습니다 "
                             f"(최대 {self.cfg.fight_leash * self.cfg.fight_leash_hit_mult:.0f}m)")
                self._step_toward(cur.xz, target.pos.xz, radius=engage * 0.5)
                in_range_since = None
            else:
                # 사거리 안이다. 자동공격이 때리도록 그냥 둔다.
                # (브리지는 마지막 명령이 살아 있는 동안 계속 걸으므로 세워야 한다)
                if self.bridge is not None:
                    self.bridge.stop()
                now = time.time()
                if in_range_since is None:
                    in_range_since = now
                if self._is_down():
                    # 쓰러져 있는 동안(부활 대기)은 못 때린 시간으로 치지 않는다. 예전에는 이 사이에 16초가 차서
                    # 멀쩡한 적을 '못 때리는 적'으로 무시했고, 거울 속의 심판 마지막 섬에서 처치 점수가 704/720 에
                    # 멈춰 포탈 F 가 끝내 안 떴다 (지인 로그 2026-12-15 18:30·18:37 - 둘 다 부활 직후 무시).
                    held = None
                    in_range_since = None
                    time.sleep(0.5)
                    continue
                if held is None:
                    held = (target.id, now, target.hp)
                elif now - held[1] >= self.cfg.fight_untouchable_sec:
                    name = (getattr(target, "name", "") or self._names.get(target.id) or "이름 모름") \
                        + f"(템플릿 {getattr(target, 'template_id', 0)})"
                    self._ignored[target.id] = name
                    self.log(f"  [전투] '{name}'(HP {hp_pct:.0f}%)에 {now - held[1]:.0f}초 붙어 있어도 피해가 "
                             "전혀 없습니다 - 지금은 못 때리는 적으로 보고 이번 주행에서는 무시합니다.")
                    held = None
                    in_range_since = None
                    continue
                quiet = now - max(last_damage, in_range_since)
                if not kicked and self.on_no_damage is not None \
                        and quiet >= self.cfg.fight_no_damage_sec:
                    kicked = True       # 한 전투에 한 번만. 무적 구간 같은 것에 계속 반응하지 않는다
                    self.log(f"  [전투] 적 옆에 붙어 있는데 {quiet:.0f}초 동안 피해가 없습니다")
                    self.on_no_damage()
                    last_damage = time.time()
                time.sleep(0.5)

        self.log("  [전투] 시간이 너무 걸립니다. 그냥 지나갑니다 (남은 적은 이번 주행에서 무시).")
        try:
            for e in self._enemies_near(self.api.position_or_last().xz):
                self._ignored[e.id] = getattr(e, "name", "") or "이름 모름"
        except Exception:
            pass
        return True

    # --- 워프 지점 ----------------------------------------------------------

    def _warp_action(self, wp: Waypoint, key: str,
                     should_stop: Callable[[], bool]) -> None:
        """워프 지점의 액션. 프롬프트를 보고 누르고, 워프했는지 확인한다.

        [F]는 말풍선 프롬프트가 떠 있을 때만 먹는다. 도착하자마자 누르면
        아직 프롬프트가 안 떠서 아무 일도 일어나지 않는데, 그걸 모르고
        다음 단계로 넘어가면 원래 방에 남은 채로 워프 저편의 좌표를 향해
        걸어간다 — 벽에 계속 비비게 되는 원인이다.

        그래서 (1) 프롬프트를 기다렸다 누르고, (2) 좌표가 실제로 튀었는지로
        워프를 확인하고, (3) 안 됐으면 다시 누른다.
        """
        self._seek_wp = wp
        try:
            self._warp_action_inner(wp, key, should_stop)
        finally:
            self._seek_wp = None

    def _moved_on_from(self, wp: Waypoint) -> bool:
        """F 워프 지점(wp)에서 할 일을 하는 사이에 게임이 캐릭터를 경로 뒤쪽으로 이미 옮겨 놓았는가.

        거울 속의 심판은 발판 뒤 잡몹을 다 잡으면 보스방으로 저절로 옮겨 준다. 녹화 때는 F 를 눌렀던
        자리라 봇은 거기서 프롬프트를 찾는데, 그 사이 옮겨지면 섬으로 되돌아가려 했다.
        """
        cur = self.api.position_or_last()
        if cur is None or distance(cur.xz, wp.xz) < self.cfg.teleport_min:
            return False
        pts = self.route.points
        k0 = next((i for i, p in enumerate(pts) if p.number == wp.number), len(pts))
        return any(distance(cur.xz, pts[k].xz) <= self.cfg.teleport_near for k in range(k0 + 1, len(pts)))

    def _portal_up(self) -> bool:
        """점수 워프 던전(거울)에서 포탈 F(portal_btn)가 지금 누를 수 있게 떠 있는가. 2초에 한 번만 게임에 묻는다."""
        if self.warp_goal is None or self.bridge is None or not hasattr(self.bridge, "interactions"):
            return False
        now = time.time()
        if now - self._portal_checked[0] < 2.0:
            return self._portal_checked[1]
        up = False
        try:
            up = any(p.get("cond") and p.get("btn") == self.cfg.portal_btn for p in self.bridge.interactions())
        except (BridgeError, LuaError):
            up = False
        self._portal_checked = (now, up)
        return up

    def _is_down(self) -> bool:
        """내 캐릭터가 쓰러져 있는가 (상태 9). 못 읽으면 False."""
        if self.bridge is None or not hasattr(self.bridge, "actor_state"):
            return False
        try:
            return self.bridge.actor_state() == 9
        except (BridgeError, LuaError):
            return False

    def _goal_full(self) -> bool:
        """처치 점수가 다 찼는가 (처치 점수로 넘어가는 던전만, 2초마다 한 번 읽는다). 못 읽으면 False."""
        if self.warp_goal is None:
            return False
        now = time.time()
        if now - getattr(self, "_goal_polled", 0.0) >= 2.0:
            self._goal_polled = now
            try:
                g = self.warp_goal()
            except Exception:
                g = None
            self._goal_last = g
        g = getattr(self, "_goal_last", None)
        return g is not None and g[1] > 0 and g[0] >= g[1]

    def _portal_prompt(self, wp: Waypoint, btn: Optional[int] = None) -> Optional[dict]:
        """워프 지점 근처(portal_near 안)에 뜬, 지금 누를 수 있는 F 중 지점에 가장 가까운 것.

        내 위치가 아니라 녹화한 워프 지점 기준이다 - 싸우다 밀려나 6m 밖에 있어도 포탈을 찾는다.
        위치를 모르는 F 는 고르지 않는다 (그쪽으로 걸어갈 수 없다)."""
        best: Optional[Tuple[float, dict]] = None
        for p in self.bridge.interactions():
            if not p.get("cond") or p.get("x") is None:
                continue
            if btn is not None and p.get("btn") != btn:
                continue
            d = distance(wp.xz, Vec2(float(p["x"]), float(p["z"])))
            if d <= self.cfg.portal_near and (best is None or d < best[0]):
                best = (d, p)
        return best[1] if best is not None else None

    def _wait_auto_warp(self, wp: Waypoint, should_stop: Callable[[], bool]) -> None:
        """처치 점수가 다 차면 넘어가는 던전의 '워프 지점'(거울 속의 심판 78번).

        하드는 점수가 다 차면 게임이 저절로 옮겨 준다 (사용자: "섬 끝에 F 없다"). 마스터는 저절로 안 옮겨 주고
        그 자리에 포탈 F(버튼 621101)가 뜬다 - 눌러야 넘어간다 (2026-12-14 실측). 그래서:
          - 점수가 덜 찼으면 남은 적을 잡으며 기다린다. 그래도 포탈 F(621101)가 뜨면 바로 누른다 (봇이 읽는 점수와
            게임이 포탈을 띄우는 기준이 다를 때가 있다)
          - 다 찼으면 싸우지 않는다. 지점 근처의 F 를 찾아 그 F 의 실제 위치까지 걸어가서 그 F 를 누르고,
            3초 안에 옮겨졌는지 본다. 안 옮겨졌으면 F 위에 더 바짝 붙어 다시 누른다
          - F 가 없으면 지점에 서서 기다린다 (하드: 게임이 옮겨 준다)
        끝내 안 옮겨지면 이번 판은 여기서 접는다.
        """
        deadline = time.time() + self.cfg.warp_goal_wait
        last_log, g, presses, retry_at = 0.0, None, 0, time.time()
        portal_seen_at, told_early, stall = 0.0, False, None
        self._log_score_raw(wp, "포탈 자리 도착")
        while time.time() < deadline and not should_stop():
            if self._moved_on_from(wp):
                how = f"포탈 F 를 {presses}번 눌러" if presses else "게임이"
                self.log(f"  [{wp.number}번] 처치 점수가 다 차서 {how} 보스방 쪽으로 넘어갔습니다")
                return
            try:
                g = self.warp_goal()
            except Exception:
                g = None
            full = g is None or (g[1] > 0 and g[0] >= g[1])
            now = time.time()
            if g is not None and not full:
                if stall is None or stall[0] != g[0]:
                    stall = (g[0], now, False)
                elif not stall[2] and now - stall[1] >= 30.0:
                    stall = (g[0], stall[1], True)
                    self._log_score_raw(wp, f"점수가 30초째 {g[0]} 에서 안 오름")
            if now - last_log >= 10.0:
                last_log = now
                if g is not None:
                    note = f" ({g[2]})" if len(g) > 2 and g[2] else ""
                    tail = "포탈 F 를 찾아 누릅니다" if full else "다 차면 포탈로 갑니다. 남은 적을 잡으며 기다립니다"
                    self.log(f"  [{wp.number}번] 처치 점수 {g[0]}/{g[1]}{note} - {tail}")
                else:
                    self.log(f"  [{wp.number}번] 처치 점수를 못 읽었습니다 - 포탈 F 를 찾으며 기다립니다")
            # 포탈 F 는 점수와 상관없이 늘 찾는다. 봇이 읽는 점수가 720 에 못 미쳐도 게임은 포탈을 띄운다
            # (지인 로그 2026-12-15 18:58·19:06·19:14·19:21: 704~712/720 에서 봇은 기다리기만 했고 사람이 F 를 눌러
            # 넘어감 - 18:30·18:37 은 아무도 안 눌러 180초 뒤 판을 접었다). 점수가 덜 찼을 때는 포탈 버튼만 본다.
            p = None
            if self.bridge is not None and (full or now - portal_seen_at >= 1.0):
                portal_seen_at = now
                try:
                    p = self._portal_prompt(wp, None if full else self.cfg.portal_btn)
                except (BridgeError, LuaError):
                    p = None
            if p is not None:
                if not full and not told_early:
                    told_early = True
                    self.log(f"  [{wp.number}번] 처치 점수는 {g[0]}/{g[1]} 로 읽히지만 포탈 F 가 떠 있습니다 - 누릅니다")
                    self._log_score_raw(wp, "포탈이 떴는데 점수가 덜 참")
                if self._press_portal(wp, p, presses, should_stop):
                    presses += 1
                continue
            if full and self.bridge is not None:
                # F 가 아직 없다 - 지점에 서서 기다린다 (하드는 게임이 옮겨 준다)
                self._hold_at(wp, should_stop, 1.0)
                continue
            # 점수가 모자란데 근처에 잡을 적이 없다: 무시해 둔 적을 다시 잡으러 가고, 더 넓게 찾는다.
            if not full and now - retry_at >= 15.0:
                retry_at = now
                if self._ignored:
                    self.log(f"  [{wp.number}번] 처치 점수가 모자랍니다 - 못 때린다고 무시했던 적 "
                             f"{len(self._ignored)}마리를 다시 잡으러 갑니다")
                    self._ignored.clear()
            pos = self.api.position_or_last()
            radius0 = self.cfg.fight_radius
            if not full:
                self.cfg.fight_radius = max(radius0, self.cfg.portal_hunt_radius)
            try:
                fought = pos is not None and self._maybe_fight(pos.xz, should_stop, force=True)
            finally:
                self.cfg.fight_radius = radius0
            if not fought:
                if pos is not None and not full and distance(pos.xz, wp.xz) > 3.0 and self.bridge is not None:
                    self._hold_at(wp, should_stop, 0.5)     # 싸우다 멀어졌으면 포탈 자리로 돌아와 기다린다
                else:
                    time.sleep(0.5)
        if should_stop():
            return
        got = f" (처치 점수 {g[0]}/{g[1]}, 포탈 F {presses}번 누름)" if g is not None else ""
        self.log(f"  [{wp.number}번] {self.cfg.warp_goal_wait:.0f}초를 기다려도 옮겨지지 않았습니다{got}. "
                 "이번 회차를 여기서 중단합니다.")
        self._warp_failed = wp.number

    def _log_score_raw(self, wp: Waypoint, why: str) -> None:
        """처치 점수를 왜 못 읽는지 보려고, 게임의 던전 변수 목록을 그대로 남긴다 (지인 로그: 704 에서 멈춤)."""
        raw = getattr(self.bridge, "dungeon_vars_raw", None)
        if raw is None:
            return
        try:
            self.log(f"  [{wp.number}번] [점수 진단] {why}: {raw()}")
        except (BridgeError, LuaError) as e:
            self.log(f"  [{wp.number}번] [점수 진단] {why}: 읽기 실패 {e}")

    def _hold_at(self, wp: Waypoint, should_stop: Callable[[], bool], secs: float) -> None:
        """지점(wp)으로 가서 secs 동안 서 있는다."""
        end = time.time() + secs
        while time.time() < end and not should_stop():
            try:
                self.bridge.move(wp.x, wp.z, radius=1.0, ttl=0.5)
            except BridgeError:
                pass
            time.sleep(0.25)

    def _press_portal(self, wp: Waypoint, p: dict, presses: int, should_stop: Callable[[], bool]) -> bool:
        """포탈 F(p) 의 실제 위치로 가서 그 F 를 누르고 3초 동안 옮겨지는지 본다. 눌렀으면 True.

        누를수록 더 바짝 붙는다 (1.5m -> 0.6m -> 0.3m). 누른 뒤 위치가 바뀌었는지는 부르는 쪽이 본다."""
        target = Vec2(float(p["x"]), float(p["z"]))
        radius = (1.5, 0.6, 0.3)[min(presses, 2)]
        end = time.time() + 6.0
        while time.time() < end and not should_stop():
            cur = self.api.position_or_last()
            if cur is not None and distance(cur.xz, target) <= radius + 0.2:
                break
            try:
                self.bridge.move(target.x, target.z, radius=radius, ttl=0.5)
            except BridgeError:
                pass
            time.sleep(0.2)
        try:
            self.bridge.stop()
        except BridgeError:
            pass
        if should_stop():
            return False
        cur = self.api.position_or_last()
        far = distance(cur.xz, target) if cur is not None else -1.0
        try:
            ok = self.bridge.interact(int(p["uuid"]))
        except (BridgeError, LuaError) as e:
            self.log(f"  [{wp.number}번] 포탈 F 를 누르지 못했습니다: {e}")
            return False
        self.log(f"  [{wp.number}번] 포탈 F 누름 ({presses + 1}번째, 버튼 {p.get('btn')}, F 까지 {far:.1f}m, "
                 f"{'실행됨' if ok else '게임이 거부'}) - 옮겨지는지 봅니다")
        end = time.time() + 3.0
        while time.time() < end and not should_stop():
            if self._moved_on_from(wp):
                break
            time.sleep(0.25)
        return True

    def _warp_action_inner(self, wp: Waypoint, key: str,
                           should_stop: Callable[[], bool]) -> None:
        if self.warp_goal is not None:
            self._wait_auto_warp(wp, should_stop)
            return
        for attempt in range(1, self.cfg.warp_attempts + 1):
            if should_stop():
                return
            if self._moved_on_from(wp):
                self.log(f"  [{wp.number}번] 게임이 이미 앞쪽으로 옮겨 놓았습니다 - F 없이 넘어갑니다")
                return

            readable = key == "f" and self._prompts_readable()
            if self.wait_prompt is not None:
                if self._seek_prompt(wp, should_stop):
                    self.log(f"  [{wp.number}번] 상호작용 프롬프트 확인")
                elif should_stop():
                    return
                elif self._moved_on_from(wp):
                    self.log(f"  [{wp.number}번] 게임이 이미 앞쪽으로 옮겨 놓았습니다 - F 없이 넘어갑니다")
                    return
                elif readable and self._wait_event_prompt(wp, should_stop):
                    self.log(f"  [{wp.number}번] 상호작용 프롬프트 확인 (이벤트가 끝나고 나타남)")
                elif should_stop():
                    return
                elif self._moved_on_from(wp):
                    self.log(f"  [{wp.number}번] 게임이 이미 앞쪽으로 옮겨 놓았습니다 - F 없이 넘어갑니다")
                    return
                elif readable and wp.number not in self._prev_f_retried and self._retry_previous_f(wp, should_stop):
                    self.log(f"  [{wp.number}번] 상호작용 프롬프트 확인 (앞 F 를 다시 누른 뒤)")
                elif should_stop():
                    return
                elif readable:
                    # 게임이 F 가 없다고 직접 알려 준다 - 키로 눌러 봐야 아무 일도 없고 창만 앞으로 나온다.
                    self.log(f"  [{wp.number}번] {self.cfg.warp_event_wait:.0f}초를 더 기다려도 F 가 나타나지 "
                             "않았습니다. 이번 회차를 여기서 중단합니다.")
                    self._warp_failed = wp.number
                    return
                else:
                    self.log(f"  [{wp.number}번] 프롬프트를 끝내 못 찾았습니다. "
                             f"그래도 '{key}'를 눌러봅니다.")

            before = self.api.position_or_last()
            self.log(f"  [{wp.number}번] 워프 액션 '{key}' 실행 ({attempt}회차)")
            # 브리지로 F 목록을 읽을 수 있으면 게임에 직접 시키고 키는 누르지 않는다 (키는 게임 창을 앞으로
            # 끌어온다). 마지막 시도만 실제 키로 누른다 - 브리지 호출이 '실행했다'고 했는데 워프가 안 되는
            # 장치가 있을 수도 있어서. 브리지가 없으면 예전처럼 두 번째부터 키로 누른다.
            key_only = attempt > 1 and (attempt == self.cfg.warp_attempts or not readable)
            self._tap_action(key, allow_bridge=not key_only, allow_key=key_only or not readable)

            if before is None:
                self.log("  좌표를 못 읽어 워프 확인을 건너뜁니다.")
                return
            if self._warped(before.xz, should_stop):
                self.log(f"  [{wp.number}번] 워프 확인")
                self._spd_at = None
                self._speed = 0.0
                self._fast_told = False
                self._seen_pos = None
                if wp.number == self.route.points[-1].number:
                    # 마지막 지점의 워프는 보스방행이다. 지금은 컷신이 재생 중이라
                    # 캘리브레이션이 안 된다. 컷신을 기다린 뒤 runner가 잰다.
                    self.log("  마지막 지점 - 방향 재측정은 보스방에서 합니다")
                    return
                self._after_warp(wp, should_stop)
                self._spd_at = None
                self._speed = 0.0
                self._fast_told = False
                self._seen_pos = None
                return

            self.log(f"  [{wp.number}번] 워프하지 않았습니다.")

        self.log(f"  [{wp.number}번] 워프를 확인하지 못했습니다. "
                 "이번 회차를 여기서 중단합니다.")
        self._warp_failed = wp.number

    def _seek_prompt(self, wp: Waypoint,
                     should_stop: Callable[[], bool]) -> bool:
        """[F] 말풍선이 보일 때까지 움직이면서 찾는다. 보였으면 True.

        프롬프트는 상호작용 사거리 안에 있을 때만 뜬다. 도착 판정 반경이 1.5라
        사거리 밖에서 멈출 수 있고, 그 자리에 서서 기다리면 아무리 기다려도
        안 뜬다. 그래서 (1) 기록된 좌표에 더 바짝 붙고, (2) 그래도 안 뜨면
        그 주변을 조금씩 훑는다.

        훑기는 지점을 중심으로 4방향을 번갈아 밀었다가 돌아오는 식이다.
        한 방향으로 나갔다가 다음 회차에 '반경 밖'으로 판정돼 다시 중심으로
        붙기 때문에, 멀리 헤매지 않고 지점 주변만 맴돈다.
        """
        if self.wait_prompt is None:
            return False
        if self._prompt_wait(self.cfg.warp_prompt_poll):
            return True

        self.log(f"  [{wp.number}번] 프롬프트가 안 보입니다. "
                 "지점에 붙으면서 찾습니다.")
        deadline = time.time() + self.cfg.warp_seek_sec

        # 1) 기록된 좌표에 바짝 붙는다. 대부분 여기서 뜬다.
        if self._walk_seeking(wp.xz, self.cfg.warp_seek_radius,
                              should_stop, deadline):
            return True

        # 2) 그래도 안 뜨면 지점을 중심으로 4방향을 나갔다 돌아오며 훑는다.
        #    한 방향을 끝까지 밀어야 사거리에 걸린다 — 매 스텝 방향을 바꾸면
        #    제자리에서 진동만 한다.
        probes = [Vec2(1.0, 0.0), Vec2(0.0, 1.0), Vec2(-1.0, 0.0), Vec2(0.0, -1.0)]
        i = 0
        while time.time() < deadline and not should_stop():
            if self._moved_on_from(wp):
                return False
            probe = probes[i % len(probes)]
            i += 1
            self.log(f"  [{wp.number}번] 주변 훑기 "
                     f"({i}/{len(probes)}방향)")
            if self._walk_seeking(wp.xz + probe * self.cfg.warp_nudge_dist,
                                  0.4, should_stop, deadline):
                return True
            if self._walk_seeking(wp.xz, self.cfg.warp_seek_radius,
                                  should_stop, deadline):
                return True

        return False

    def _retry_previous_f(self, wp: Waypoint, should_stop: Callable[[], bool]) -> bool:
        """워프 F 가 끝내 안 뜰 때 한 번: 바로 앞의 F 지점('부르기' 같은 것)으로 돌아가 F 가 아직 있으면 다시
        누르고, 워프 지점으로 돌아와 다시 기다린다. 워프 F 가 떴으면 True.

        76번 '만진다'는 73번 '윌다 부르기'를 눌러야 나오는 이벤트 끝에 뜬다. 부르기가 안 눌렸으면(또는 이벤트가
        처음으로 돌아갔으면) 기다려도 소용없다. 앞쪽 워프 지점을 넘어서까지 돌아가지는 않는다.
        """
        self._prev_f_retried.add(wp.number)
        pts = self.route.points
        k = next((i for i, p in enumerate(pts) if p.number == wp.number), None)
        if k is None:
            return False
        prev = None
        for j in range(k - 1, max(-1, k - 8), -1):
            p = pts[j]
            if p.number in self.warp_waypoints:
                break
            if self.actions.get(p.number) == "f" and distance(p.xz, wp.xz) <= 40.0:
                prev = p
                break
        if prev is None:
            return False
        self.log(f"  [{wp.number}번] F 가 안 나타나서 앞의 {prev.number}번 F 지점으로 돌아가 봅니다")
        deadline = time.time() + 25.0
        found = self._walk_seeking(prev.xz, self.cfg.warp_seek_radius, should_stop, deadline, max_steps=60) \
            or self._prompt_wait(3.0)
        if should_stop():
            return False
        if not (found and self._interact()):
            self.log(f"  [{prev.number}번] 거기에도 F 가 없습니다")
            return False
        self.log(f"  [{prev.number}번] F 를 다시 눌렀습니다 - {wp.number}번으로 돌아가 다시 기다립니다")
        return self._wait_event_prompt(wp, should_stop)

    def _wait_event_prompt(self, wp: Waypoint, should_stop: Callable[[], bool]) -> bool:
        """훑어도 F 가 없을 때, 이벤트가 끝나야 나타나는 F 를 그 자리에서 기다린다. 나타났으면 True.

        황폐한 정원(2026-11-24 실측): 83번 '파파라 부르기' -> 파파라의 시련(맞을 수 없는 '시련' 몹들) 약 36초
        -> 90번 자리에 '만진다'가 나타나고, 그걸 눌러야 워프한다. 76번('윌다 부르기' -> 약 38초 뒤 '만진다')도
        같다. 예전에는 9초씩 세 번 누르고 포기해서 판이 실패했다. 기다리는 동안 근처 적은 잡는다.
        """
        started = time.time()
        deadline = started + self.cfg.warp_event_wait
        self.log(f"  [{wp.number}번] F 가 아직 없습니다 - 이벤트가 끝나 나타나기를 최대 "
                 f"{self.cfg.warp_event_wait:.0f}초 기다립니다")
        last_log = started
        while time.time() < deadline and not should_stop():
            if self._moved_on_from(wp):
                return False
            cur = self.api.position_or_last()
            # 근처 적부터 잡는다 (이벤트 몹을 잡아야 끝나는 이벤트도 있다). 잡은 뒤 지점으로 돌아온다.
            if cur is not None and self._maybe_fight(cur.xz, should_stop, force=True):
                cur = None
            elif cur is not None and distance(cur.xz, wp.xz) > self.cfg.warp_seek_radius + 1.0:
                self._step_toward(cur.xz, wp.xz, radius=self.cfg.warp_seek_radius)
            else:
                self._release()
            if self._prompt_wait(1.0):
                return True
            now = time.time()
            if now - last_log >= 15.0:
                last_log = now
                self.log(f"  [{wp.number}번] F 를 기다리는 중 ({now - started:.0f}초째)")
        return False

    def _walk_seeking(self, target: Vec2, tolerance: float,
                      should_stop: Callable[[], bool], deadline: float,
                      max_steps: int = 10) -> bool:
        """target까지 걸으면서 매 스텝 프롬프트를 본다. 프롬프트를 봤으면 True.

        도착했거나 스텝을 다 썼으면 False — 호출한 쪽이 다음 방향으로 넘어간다.
        """
        for _ in range(max_steps):
            if should_stop() or time.time() >= deadline:
                return False
            if self._seek_wp is not None and self._moved_on_from(self._seek_wp):
                return False                # 게임이 옮겨 놓았다 - 찾을 필요가 없다
            cur = self.api.position_or_last()
            if cur is None:
                time.sleep(0.3)
                continue
            # 근처에 칠 수 있는 적이 있으면 그것부터. F 를 찾는다고 몹을 두고 지점으로만 오가면 맞기만 한다
            # (황폐한 정원 76번: '윌다 부르기' 뒤 나온 몹 사이로 26초 동안 지점 주변만 오갔다 - 사용자 제보).
            if self._maybe_fight(cur.xz, should_stop, force=True):
                if self._prompt_wait(0.2):
                    return True
                continue
            if distance(cur.xz, target) <= tolerance:
                return False
            self._step_toward(cur.xz, target, radius=tolerance * 0.5)
            if self._prompt_wait(self.cfg.warp_prompt_poll):
                return True
        return False

    def _jump(self) -> None:
        """한 번 점프한다. 브리지가 있으면 키를 누르지 않고 게임에 직접 시킨다."""
        self._last_jump = time.time()
        if self.bridge is not None:
            try:
                self.bridge.jump()
                return
            except (BridgeError, LuaError) as e:
                self.log(f"  [브리지] 점프 호출 실패, 키로 누릅니다: {e}")
        self.kb.tap("space", duration=0.08)

    def _room_ahead(self, pos: Vec2, index: int) -> float:
        """지금 자리에서, 다음에 멈춰야 할 곳(점프가 아닌 액션이 있는 지점이나 경로 끝)까지 남은 길."""
        pts = self.route.points
        room = distance(pos, pts[index].xz)
        for i in range(index, len(pts) - 1):
            act = self.actions.get(pts[i].number)
            if (act and act != "jump") or room >= self.cfg.sprint_room:
                break
            room += distance(pts[i].xz, pts[i + 1].xz)
        return room

    def _teleported_ahead(self, pos: Vec2, index: int, y: Optional[float] = None) -> Optional[int]:
        """직전에 본 자리에서 한 번에 멀리 튀었고, 그 자리가 경로 뒤쪽 지점 근처면 그 지점 번호(인덱스)."""
        prev, self._seen_pos = self._seen_pos, pos
        prev_y, self._seen_y = getattr(self, "_seen_y", None), y
        self._back_to = None
        if prev is None:
            return None
        jump = distance(prev, pos)
        if y is not None and prev_y is not None:
            jump3 = (jump * jump + (y - prev_y) ** 2) ** 0.5     # 낙사 부활은 높이도 크게 바뀐다
        else:
            jump3 = jump
        if jump3 < self.cfg.teleport_min:
            return None
        pts = self.route.points
        to_target = distance(pos, pts[index].xz)
        best, best_d = None, self.cfg.teleport_near + 1e-6
        if jump >= self.cfg.teleport_min and to_target > self.cfg.teleport_near:
            for k in range(index + 1, len(pts)):
                d = distance(pos, pts[k].xz)
                if d < best_d:
                    best, best_d = k, d
        if best is None and y is not None:
            # 뒤쪽으로 옮겨졌다 = 떨어져서 게임이 되살린 자리 (낙사 부활). 그 근처 지점부터 다시 간다.
            # 안 그러면 원래 목표로 곧장 걸어가 같은 낭떠러지로 계속 떨어진다
            # (2026-12-01 08:10 검은 안개 요새 87번 점프 1.3m -> 낙사 -> 83번 근처 부활 -> 89번으로 직진, 30초 무한 낙사).
            # 목표에서 8m 안이어도 뒤쪽 지점이 더 가까우면 그리로 (08:53 86번 목표, 부활 자리가 5~7m 라 못 잡고 30초 낙사).
            bd = min(self.cfg.teleport_near, to_target - 1.0) + 1e-6
            for k in range(index - 1, max(-1, index - 80), -1):
                d = distance(pos, pts[k].xz)
                if d < bd and abs(pts[k].y - y) < 6.0:
                    self._back_to, bd = k, d
        return best

    def _rescue_height(self, index: int) -> Optional[float]:
        """index(점프 지점)에서 뛴 뒤 이 높이 아래로 떨어지면 2단 점프로 구한다. 모르면 None."""
        pts = self.route.points
        jump = pts[index]
        if index + 1 < len(pts):
            nxt = pts[index + 1]
            if distance(nxt.xz, jump.xz) < 6.0 and nxt.y > jump.y + 3.0:
                return None     # 수직 빛기둥 구간: 천천히 올라간 뒤 다음 점프를 해야 하므로 즉시 2단 점프하지 않는다
        land_y = None
        for k in range(index + 1, min(index + 4, len(pts))):
            p = pts[k]
            if distance(p.xz, jump.xz) > 12.0:
                break
            if p.y < jump.y + 0.5:          # 꼭대기(공중에서 찍힌 점)가 아니다 = 내려선 자리
                land_y = p.y
                break
        if land_y is None:
            land_y = jump.y
        return min(jump.y, land_y) - self.cfg.jump_rescue_drop

    def _log_jump_trace(self, why: str, count: int = 1) -> None:
        """게임 안 점프 기록(최근 count 개)을 로그에 남긴다 - 다른 PC 의 낙사 원인을 로그로 보려고.

        한 줄 형식: '누르기 전 8프레임(상태:x:y:z:ms) | 누른 뒤 프레임(번호:상태:x:y:z:누른 뒤 ms)'.
        """
        if self.bridge is None or not hasattr(self.bridge, "jump_trace"):
            return
        try:
            lines = self.bridge.jump_trace()[-count:]
        except (BridgeError, LuaError):
            return
        for l in lines:
            self.log(f"  [점프 기록] {why}: {l}")

    def _report_flight(self) -> None:
        """게임이 지켜본 마지막 점프가 끝났으면 (착지 거리, 2단 점프로 구했는지) 로그에 남긴다."""
        if self._flight_of is None or self.bridge is None or time.time() - self._last_jump < 0.3:
            return
        try:
            state, dist, rescued = self.bridge.flight_state()
        except (BridgeError, LuaError, AttributeError):
            self._flight_of = None
            return
        if state == "air":
            if time.time() - self._last_jump > 5.0:
                self._flight_of = None
            return
        if state == "landed":
            try:
                tries, took_off, first_st = self.bridge.jump_try_state()
            except (BridgeError, LuaError, AttributeError):
                tries, took_off, first_st = 0, True, -1
            retry = f" (점프 입력이 무시돼 {tries}번 눌렀습니다, 처음 상태 {first_st})" if tries > 1 else ""
            self.log(f"  [{self._flight_of}번] 착지 - 뛴 자리에서 {dist:.1f}m"
                     + (" (모자라서 공중에서 한 번 더 뛰었습니다)" if rescued else "") + retry)
            if dist < 1.5 and not rescued:
                self._log_jump_trace(f"{self._flight_of}번 짧은 점프")
            pts = self.route.points
            k = next((i for i, p in enumerate(pts) if p.number == self._flight_of), None)
            if tries > 0 and not took_off:
                # 몇 번을 눌러도 안 떴다 - 틈 앞에 서 있거나 걸어 나가는 중이다. 물러났다가 다시 뛴다.
                done = self._rejumps.get(self._flight_of, 0) if hasattr(self, "_rejumps") else 0
                self.log(f"  [{self._flight_of}번] 점프가 끝내 안 됐습니다 ({tries}번 누름, 상태 {first_st})")
                if k is not None and done < 2:
                    self._short_jump = k
                self._flight_of = None
                return
            # 점프가 짧게 끝나 틈 앞에 내려섰다 (검은 안개 요새 87번: 정상 3.9m, 가끔 1.4m -> 다음 지점(틈 위 공중)으로
            # 걸어가다 낙사, 2026-12-01 08:10·08:20). 녹화된 다음 지점까지 거리의 40% 도 못 갔으면 다시 뛴다.
            # 기본 꺼짐: 164번(정상 착지 2.9m)이 1.8m 로 내려선 걸 짧은 점프로 보고 멀쩡히 건넌 뒤 되돌아갔다
            # (사용자 지적, 08:56). 87번 짧은 점프의 진짜 원인(점프 직전 대시)은 sprint_jump_room 으로 고쳤다.
            if self.cfg.rejump_short and k is not None and k + 1 < len(pts) and not rescued:
                expect = distance(pts[k].xz, pts[k + 1].xz)
                tries = self._rejumps.get(self._flight_of, 0) if hasattr(self, "_rejumps") else 0
                if expect >= 3.5 and dist < 0.4 * expect and tries < 2:
                    self._short_jump = k
        self._flight_of = None

    def _in_jump_zone(self, pos: Vec2, index: int) -> bool:
        """공중이거나(뛴 지 얼마 안 됨) 점프 지점이 코앞이다 - 길목 전투로 멈추면 안 되는 때."""
        if time.time() - self._last_jump < self.cfg.sprint_after_jump:
            return True
        return self._jump_ahead(pos, index, self.cfg.jump_arm_dist) < self.cfg.jump_arm_dist

    def _jump_ahead(self, pos: Vec2, index: int, enough: float) -> float:
        """다음 점프 지점까지 남은 길 (enough 를 넘으면 거기서 그만 센다). 없으면 inf."""
        pts = self.route.points
        room = distance(pos, pts[index].xz)
        for i in range(index, len(pts)):
            if self._is_jump(pts[i]):
                return room
            if room >= enough or i + 1 >= len(pts):
                break
            room += distance(pts[i].xz, pts[i + 1].xz)
        return float("inf")

    def _maybe_sprint(self, pos: Vec2, index: int) -> None:
        """걷는 속도로 가고 있으면 대시를 한 번 넣어 달리기 모드로 바꾼다.

        매 스텝 부른다. 달리기 모드는 멈추면 풀리므로(전투, F 지점) 다시 걷기 시작하면
        여기서 다시 넣게 된다. 막혀서 느린 것과 구별하려고 아주 느릴 때는 넣지 않고,
        F 지점이나 경로 끝이 가까우면 지나치지 않게 넣지 않는다.
        """
        if not self.cfg.sprint or self.bridge is None:
            return
        now = time.time()
        track = self._track
        if track and now - track[-1][0] > 0.6:
            track.clear()                   # 한동안 걷지 않았다 (전투, 액션): 새로 잰다
        track.append((now, pos))
        while len(track) > 2 and now - track[1][0] >= self.cfg.sprint_window:
            track.pop(0)
        span = now - track[0][0]
        if span < self.cfg.sprint_window:
            return
        speed = distance(track[0][1], pos) / span
        if not (self.cfg.sprint_min_speed <= speed < self.cfg.sprint_below):
            return
        if now - self._last_rush < self.cfg.sprint_retry:
            return
        if self._room_ahead(pos, index) < self.cfg.sprint_room:
            return
        if now - self._last_jump < self.cfg.sprint_after_jump:
            return                          # 공중이다
        if self._jump_ahead(pos, index, self.cfg.sprint_jump_room) < self.cfg.sprint_jump_room:
            return                          # 대시가 발판 끝을 넘어가 버릴 수 있다
        self._last_rush = now
        track.clear()
        rush = getattr(self.bridge, "rush", None)
        if rush is None:
            self.cfg.sprint = False         # 대시를 시킬 수 없는 브리지다
            return
        try:
            rush()
        except (BridgeError, LuaError) as e:
            self.log(f"  [브리지] 달리기 전환 실패 - 이번 주행은 걸어서 갑니다: {e}")
            self.cfg.sprint = False
            return
        self._rushes += 1
        if self._rushes == 1:
            self.log(f"  달리기 모드로 전환 (속도 {speed:.1f} -> 대시, 키 입력 없음)")

    def _release(self) -> None:
        """이동을 멈춘다. 키를 떼고, 브리지를 쓰는 중이면 스틱도 놓는다.

        키 입력은 한 스텝이 끝나면 저절로 떼어지지만, 브리지는 마지막 명령의
        유효 시간이 남아 있는 동안 계속 걷는다. 그래서 '여기서 서야 한다'는
        지점(액션 직전, 전투 시작, 주행 종료)마다 명시적으로 멈춰야 한다.
        """
        self.kb.release_all()
        if self.bridge is not None:
            self.bridge.stop()

    def _stuck_limit(self) -> int:
        """진전 없이 몇 스텝이면 막힌 것으로 볼지.

        stuck_steps 는 키 입력 한 스텝(약 0.28초) 기준이다. 브리지는 스텝이
        훨씬 짧아서 같은 숫자를 쓰면 1초도 안 돼 막혔다고 판정한다 — 좌표가
        잠깐 늦기만 해도 걸린다. 같은 '시간'이 되도록 환산한다.
        """
        if self.bridge is None:
            return self.cfg.stuck_steps
        window = self.cfg.stuck_steps * (self.cfg.step_duration + self.cfg.settle)
        return max(self.cfg.stuck_steps, int(window / self.cfg.bridge_step) + 1)

    def _bridge_step(self, target: Vec2, radius: float) -> List[str]:
        """브리지로 한 스텝. 명령을 갱신하고 잠깐 기다린다 (그동안 계속 걷는다).

        radius 안에 들어오면 플러그인이 매 프레임 확인해서 스스로 멈춘다.
        파이썬이 한 박자 늦어도 목표를 지나치지 않는다.
        """
        state = self.bridge.move(target.x, target.z, radius=radius,
                                 ttl=self.cfg.bridge_ttl)
        self._bridge_steps += 1
        # 후킹은 첫 명령을 받은 다음 프레임에 설치된다. 몇 스텝이 지나도
        # none 이면 이 게임 버전에서 후킹 지점을 못 찾은 것이다.
        if self._bridge_steps >= 5 and state.get("inject") == "none":
            raise BridgeError("플러그인이 이동 후킹 지점을 찾지 못했습니다 (inject=none)")
        time.sleep(self.cfg.bridge_step)
        return ["bridge"]

    def _step_toward(self, cur: Vec2, target: Vec2,
                     radius: Optional[float] = None) -> List[str]:
        """목표 쪽으로 한 스텝. 누른 키를 돌려준다 (로그용).

        브리지가 있으면 그걸로 걷고, 없으면 키를 누른다. 키로 걸을 때는 실제
        이동 결과로 basis까지 보정한다.

        radius: 목표에 얼마나 붙으면 멈출지 (브리지 전용). 기본은 도착 반경의 절반.
        """
        if self.bridge is not None:
            if radius is None:
                radius = self.cfg.arrive_radius * 0.5
            try:
                return self._bridge_step(target, radius)
            except BridgeError as e:
                self.log(f"  [브리지] {e}")
                self.log("  [브리지] 키 입력 이동으로 전환합니다.")
                self.bridge = None

        keys = self.orientation.keys_for(target - cur)
        if not keys:
            return []
        self.kb.hold_for(keys, self.cfg.step_duration)
        time.sleep(self.cfg.settle)
        after = self.api.position_or_last()
        if after is not None:
            moved = after.xz - cur
            if moved.length >= self.cfg.min_move:
                self.orientation.observe(keys, moved)
        return keys

    def _warped(self, before: Vec2, should_stop: Callable[[], bool]) -> bool:
        """좌표가 크게 튀었으면 워프한 것이다.

        걸어서는 한 번에 이만큼 못 움직인다 (스텝당 1~2). 이 던전의 실측
        워프 거리는 360 이상이라 임계값 30이면 넉넉하다.
        """
        deadline = time.time() + self.cfg.warp_confirm_timeout
        while time.time() < deadline:
            if should_stop():
                return False
            time.sleep(0.4)
            cur = self.api.position()
            if cur is not None and (cur.xz - before).length >= self.cfg.warp_min_dist:
                return True
        return False

    def _next_point(self, wp: Waypoint) -> Optional[Waypoint]:
        """경로에서 wp 다음 지점. wp 가 마지막이면 None."""
        pts = self.route.points
        for i, p in enumerate(pts):
            if p.number == wp.number:
                return pts[i + 1] if i + 1 < len(pts) else None
        return None

    def _after_warp(self, wp: Waypoint,
                    should_stop: Callable[[], bool] = lambda: False) -> None:
        """워프 직후 방향을 다시 잰다.

        워프하면 카메라가 새 위치 기준으로 잡히기 때문에 지금까지 쓰던
        forward/right가 통째로 무의미해진다. observe()의 자가 보정으로는
        90도 이상 틀어진 것을 못 따라잡아서 (그 크기의 오차는 벽 미끄러짐으로
        보고 버린다) 엉뚱한 방향으로 계속 걸어간다. 그래서 여기서만은
        새로 측정한다.

        워프 직후에는 로딩 때문에 키가 씹힌다. 움직일 수 있게 된 뒤에
        측정해야 '이동 거리 0'을 보고 벽으로 오판하지 않는다.
        """
        if self.bridge is not None:
            # 브리지는 매 프레임 실제 카메라 축으로 방향을 바꾸므로 잴 것이 없다.
            # 로딩이 끝나 조작이 가능해질 때까지만 기다린다.
            #
            # 예전에는 W 키를 눌러보며 확인했다. 워프 직후에는 캐릭터가 어디를 보고
            # 있는지 모르니, 그러면 무조건 엉뚱한 쪽으로 몇 걸음 걸어가게 된다.
            # 대신 다음 지점으로 걷기 명령을 보내며 확인한다 — 풀리는 순간 그대로
            # 갈 길을 간다.
            nxt = self._next_point(wp)
            if nxt is None:
                return
            self.log(f"  [{wp.number}번] 워프 지점 - 조작 가능해질 때까지 대기")
            try:
                if not wait_until_walking(self.bridge, nxt.xz, timeout=30.0,
                                          log=lambda m: self.log("  " + m),
                                          should_stop=should_stop):
                    self.log("  워프 후 움직이지 못했습니다. 그대로 계속합니다.")
                return
            except BridgeError as e:
                self.log(f"  [브리지] {e}")
                self.log("  [브리지] 키 입력으로 확인합니다.")
                if not wait_until_movable(self.api, self.kb, timeout=30.0,
                                          log=lambda m: self.log("  " + m),
                                          should_stop=should_stop):
                    self.log("  워프 후 움직이지 못했습니다. 그대로 계속합니다.")
                return

        self.log(f"  [{wp.number}번] 워프 지점 - 시점이 바뀌므로 방향을 다시 잽니다")
        if not wait_until_movable(self.api, self.kb, timeout=30.0,
                                  log=lambda m: self.log("  " + m),
                                  should_stop=should_stop):
            self.log("  워프 후 움직이지 못했습니다. 기존 방향으로 계속합니다.")
            return
        if should_stop():
            return
        if self._recalibrate("워프 직후"):
            return

        # 워프 지점은 좁은 통로나 벽 앞인 경우가 많다. 벽에 붙어 있으면
        # 이동 거리가 안 나와서 측정이 실패한다. 한 발 물러서서 한 번 더 잰다.
        self.log("  벽에 붙어 있을 수 있습니다. 물러난 뒤 다시 잽니다.")
        self.kb.hold_for(["s"], 0.5)
        time.sleep(0.3)
        if not should_stop():
            self._recalibrate("워프 직후 재시도")

    def _recalibrate(self, reason: str = "방향이 틀어진 것으로 판단") -> bool:
        if self.bridge is not None:
            # 브리지 이동은 방향 basis를 쓰지 않는다. 틀어질 것도, 다시 잴 것도 없다.
            return True
        self.log(f"  {reason} -> 재캘리브레이션 시도")
        self._release()
        try:
            self.orientation = calibrate(self.api, self.kb,
                                         log=lambda m: self.log("  " + m))
            return True
        except Exception as e:
            self.log(f"  재캘리브레이션 실패: {e}")
            return False

    # --- 한 지점으로 이동 ---------------------------------------------------

    def _wait_pillar_rise(self, wp: Waypoint, nxt: Optional[Waypoint],
                          should_stop: Callable[[], bool]) -> None:
        """노란 빛기둥처럼 제자리에서 위로 올라가는 점프 구간: 2.5초 텀 뒤 2단 점프하고 꼭대기까지 기다린다."""
        if nxt is None or distance(nxt.xz, wp.xz) >= 6.0 or nxt.y <= wp.y + 5.0:
            return
        # 올라가는 동안 스틱을 놓으면(예전: stop) 자동전투 AI 등이 캐릭터를 기둥 밖으로 끌고 나간다
        # (2026-12-01 07:45 38번: 0.48m 에서 뛰었는데 6.6m 옆에 착지, 못 올라간 채 아래층으로 진행).
        # -> 기둥 가운데를 계속 붙잡고, 못 올라갔으면 가운데로 돌아가 다시 뛴다 (최대 3번).
        self.log(f"  [{wp.number}번] 빛기둥 상승 구간 - 2.0초 뒤 2단 점프 (목표 높이 {nxt.y:.1f})")
        top = nxt.y - 3.5
        for attempt in range(3):
            if attempt:
                cur = self.api.position_or_last()
                self.log(f"  [{wp.number}번] 빛기둥을 못 탔습니다 (높이 {cur.y if cur else 0:.1f}) - "
                         f"기둥 가운데로 돌아가 다시 뜁니다 ({attempt + 1}번째)")
                self._hold_pillar(wp, 6.0, should_stop, near=0.45)
                if should_stop():
                    return
                self._jump()
            t0 = self._last_jump or time.time()
            if self._hold_pillar(wp, max(0.0, t0 + 2.0 - time.time()), should_stop, top=top):
                break
            if should_stop():
                return
            self._jump()
            if self._hold_pillar(wp, 4.0, should_stop, top=top):
                break
            cur = self.api.position_or_last()
            if cur is not None and cur.y > wp.y + 3.0:
                # 기둥 안에서 올라가는 중이지만 느리다 - 조금 더 기다린다.
                if self._hold_pillar(wp, 5.0, should_stop, top=top):
                    break
                cur = self.api.position_or_last()
                if cur is not None and cur.y > wp.y + 3.0:
                    break       # 그래도 위쪽이다. 다음 지점으로 넘긴다.
        if self.bridge is not None:
            try:
                self.bridge.stop()
            except BridgeError:
                pass

    def _hold_pillar(self, wp: Waypoint, secs: float, should_stop: Callable[[], bool],
                     top: Optional[float] = None, near: Optional[float] = None) -> bool:
        """빛기둥 가운데(wp)를 secs 초 동안 붙잡는다. 높이 top 에 닿으면(또는 near 안에 들면) True."""
        end = time.time() + secs
        while not should_stop():
            cur = self.api.position_or_last()
            if cur is not None:
                if top is not None and cur.y >= top:
                    return True
                d = distance(cur.xz, wp.xz)
                if near is not None and d <= near:
                    return True
                if self.bridge is not None and d > 0.35:
                    try:
                        self.bridge.move(wp.x, wp.z, radius=0.3, ttl=0.5)
                    except BridgeError:
                        pass
            if time.time() >= end:
                return False
            time.sleep(0.12)
        return False

    def _left_dungeon(self) -> bool:
        """처음 시작한 던전(scene)에서 벗어났는가 (시간 초과·실패로 마을로 송환된 경우 등).

        2초 간격으로 두 번 연속 다른 scene 으로 읽힐 때만 True. 로딩 중에는 판단하지 않는다.
        이걸 안 보면 마을에서 던전 좌표를 향해 100개 지점을 헛걸음하며 시간을 버린다.
        """
        if self.bridge is None or not self._scene0:
            return False
        now = time.time()
        if now - self._scene_polled < 2.0:
            return self._scene_off >= 2
        self._scene_polled = now
        try:
            st = self.bridge.state()
        except BridgeError:
            return False
        if not st.get("in_world") or st.get("ui_loading"):
            return False
        scene = st.get("scene")
        if scene and str(scene) != self._scene0:
            self._scene_off += 1
        else:
            self._scene_off = 0
        return self._scene_off >= 2

    def _dive_tick(self, index: int, cur, since: float) -> bool:
        """낙하 구간 한 번 (공중일 때만): 낙하 지점 위에 머물며 떨어지고, 부유 중이면 부유를 끝낸다.

        처리했으면 True (호출한 쪽은 이번 차례의 이동을 건너뛴다).
        """
        pts = self.route.points
        wp = pts[index]
        now = time.time()
        st = self._dive_state
        if (st is None or st.get("index") != index) and distance(cur.xz, wp.xz) > 6.0:
            return False        # 아직 낙하 지점 위가 아니다 - 평소처럼 그쪽으로 간다 (멀리서 내려꽂으면 모자란다)
        # 공중일 때만. 땅(절벽 끝)에 서 있는데 '지점 위에 머문다'를 하면 발을 못 떼고 서 있다
        # (2026-12-01 01:20 141번: 절벽 위에서 22초). 땅이면 평소처럼 걸어서 떨어진다.
        try:
            air = self.bridge.actor_state() in (3, 14, 16, 17, 18)
        except (BridgeError, LuaError):
            air = False
        if not air:
            return False
        if st is None or st.get("index") != index:
            prev = pts[index - 1] if index > 0 else None
            way = (wp.xz - prev.xz) if prev is not None else Vec2(0.0, 0.0)
            if way.length < 0.5:
                way = wp.xz - cur.xz
            if way.length < 0.5:
                way = Vec2(1.0, 0.0)
            st = self._dive_state = {"index": index, "dir": way.normalized(), "glide_at": 0.0,
                                     "flow_off": False, "told": False}
            self.log(f"  [{wp.number}번] 낙하 구간 (지금 높이 {cur.y:.1f} -> 목표 {wp.y:.1f})")
        # 급강하 (사용자 설명): 부유(16)에서 공격 -> 활강(17), 활강에서 전진 -> 수직 낙하.
        # 게임 함수로는 부유 중 Glide(true) 가 활강 진입이다 (부유 버튼 코드가 부르는 것). 활강이면 정한 방향으로
        # 계속 민다. 활강이 0.6초 안에 안 되면 부유를 끝내고(Q) 그냥 떨어진다. 그 밖(낙하 등)에는 낙하 지점 위
        # (반경 1.5m)에 머문다 - 지점 너머를 겨누면(예전 방식) 지점 둘레를 빙빙 돌았다.
        try:
            state = self.bridge.actor_state()
            if state == 16 and not st["flow_off"]:
                if not st["glide_at"]:
                    st["glide_at"] = now
                    self.bridge.glide(True)
                    self.log(f"  [{wp.number}번] 부유 -> 활강 (키 입력 없음)")
                elif now - st["glide_at"] > 0.6:
                    st["flow_off"] = True
                    self.bridge.flow_exit()
                    self.log(f"  [{wp.number}번] 활강이 안 돼서 부유를 끝내고 떨어집니다 (Q, 키 입력 없음)")
            if state == 17 and distance(cur.xz, wp.xz) < 8.0:
                # 활강에서 '전진키' = 카메라 기준 스틱 (0, 1) 그대로 (플러그인 0.7.0 /stick). /move 로 '좌표 쪽'을
                # 밀면 카메라 기준으로는 옆일 수 있어 수직 낙하가 안 됐다 (01:46 146번: 그냥 활강 초당 10m).
                pushed = getattr(self.bridge, "stick", None) is not None and self.bridge.stick(0.0, 1.0, ttl=0.4)
                if not st["told"]:
                    st["told"] = True
                    self.log(f"  [{wp.number}번] 활강 - 전진키로 수직 낙하"
                             + ("" if pushed else " (플러그인이 0.7.0 전이라 좌표 쪽으로 밉니다)"))
                if not pushed:
                    aim = cur.xz + st["dir"] * 8.0
                    self.bridge.move(aim.x, aim.z, radius=0.1, ttl=self.cfg.bridge_ttl)
            else:
                self.bridge.move(wp.x, wp.z, radius=1.5, ttl=self.cfg.bridge_ttl)
        except (BridgeError, LuaError):
            return False
        time.sleep(self.cfg.bridge_step)
        return True

    def _goto(self, index: int, should_stop: Callable[[], bool]) -> Tuple[str, int]:
        """points[index]까지 이동. ("arrived"|"skipped"|"stopped", 도달한 마지막 index)."""
        wp = self.route.points[index]
        last_number = self.route.points[-1].number
        stuck_rounds = 0
        steps_without_progress = 0
        best_dist = float("inf")
        flow_here = self._is_flow(wp)
        jump_here = self._is_jump(wp) or flow_here
        prev_wp = self.route.points[index - 1] if index > 0 else None
        pillar_wait = (
            jump_here and not flow_here and prev_wp is not None
            and self._is_jump(prev_wp)
            and distance(prev_wp.xz, wp.xz) < 2.5
            and wp.y > prev_wp.y + 3.0
        )
        jump_closest = float("inf")
        jump_armed = False
        self._cur_index = index
        nxt = self.route.points[index + 1] if index + 1 < len(self.route.points) else None
        pillar_here = (jump_here and not flow_here and nxt is not None
                       and distance(nxt.xz, wp.xz) < 6.0 and nxt.y > wp.y + 5.0)
        drop_here = (index > 0 and wp.y < self.route.points[index - 1].y - 10.0)
        drop_since = 0.0                    # 낙하 구간 안에서 공격 하강을 시작한 시각 (무한 반복 방지용 시간 제한)
        use_jump_at = (jump_here and nxt is not None and self.bridge is not None
                       and hasattr(self.bridge, "jump_at") and not self._jump_at_broken)
        # 중간 지점이면 이동 명령이 그 지점에서 멈추지 않게 한다 (멈추면 달리기 모드가 풀린다).
        # 단, 수직 빛기둥(pillar_here)은 jump_frame_radius(0.5m) 안까지 들어가야 뛰므로 0.2m 로 걷고 앞질러 가지 않는다.
        stop_here = (index == len(self.route.points) - 1
                     or self.actions.get(wp.number) not in (None, "", "jump", "flow"))
        step_radius = 0.2 if pillar_here else (None if stop_here else self.cfg.pass_through_radius)

        while True:
            if should_stop():
                return "stopped", index - 1

            if self._left_dungeon():
                return "left", index

            self._report_flight()
            short = getattr(self, "_short_jump", None)
            if short is not None:
                self._short_jump = None
                if short < index <= short + 2:
                    if self.bridge is not None:
                        try:
                            self.bridge.stop()
                        except BridgeError:
                            pass
                    return "rejump", short
            cur = self.api.position_or_last()
            if cur is None:
                self.log("  좌표 읽기 실패 - 잠시 후 재시도")
                time.sleep(0.5)
                continue
            self._measure_speed(cur.xz)
            if self._flying_fast and not self._fast_told:
                self._fast_told = True
                self.log(f"  [{wp.number}번] 빠르게 날고 있습니다 (초당 {self._speed:.0f}m) - 도착 반경을 넓히고 "
                         "공중에서는 서거나 뛰지 않습니다")
            elif not self._flying_fast:
                self._fast_told = False
            ahead = self._teleported_ahead(cur.xz, index, cur.y)
            if ahead is not None:
                return "teleported", ahead
            if getattr(self, "_back_to", None) is not None:
                return "teleported_back", self._back_to

            ready_to_jump = True
            if pillar_wait:
                elapsed = time.time() - self._last_jump
                if elapsed < 2.0 or (cur.y < wp.y - 2.5 and elapsed < 4.5):
                    ready_to_jump = False

            if ready_to_jump and use_jump_at:
                d = distance(cur.xz, wp.xz)
                try:
                    if not jump_armed and d <= self.cfg.jump_arm_dist:
                        if flow_here:
                            self.bridge.flow_at(wp.x, wp.z, self.cfg.jump_frame_radius, self.cfg.jump_pass_radius)
                        else:
                            self.bridge.jump_at(wp.x, wp.z, self.cfg.jump_frame_radius, self.cfg.jump_pass_radius,
                                                rescue_y=self._rescue_height(index))
                        jump_armed = True
                    elif jump_armed:
                        state = self.bridge.jump_at_state()
                        if state == "done":
                            self._last_jump = time.time()
                            if not flow_here:
                                self._flight_of = wp.number
                            self.log(f"  [{wp.number}번] {'부유 (2단 점프 -> Q)' if flow_here else '점프 (게임이 그 자리에서)'}")
                            if not flow_here:
                                self._wait_pillar_rise(wp, nxt, should_stop)
                            return "arrived", index
                        if state != "armed":
                            jump_armed = False      # 시간 안에 못 닿았다. 가까워지면 다시 건다.
                except (BridgeError, LuaError) as e:
                    self.log(f"  [브리지] 게임 안 점프 걸기 실패 - 예전 방식으로 뜁니다: {e}")
                    self._jump_at_broken = True
                    use_jump_at = False
                if use_jump_at and jump_armed and d <= self.cfg.jump_lead and not pillar_here:
                    # 뛸 방향 너머를 목표로: 지점에서 서지 않고, 뛴 뒤에도 그 방향으로 스틱을 유지한다.
                    dx, dz = nxt.x - wp.x, nxt.z - wp.z
                    n = (dx * dx + dz * dz) ** 0.5 or 1.0
                    ahead = Vec2(wp.x + dx / n * 4.0, wp.z + dz / n * 4.0)
                    self._step_toward(cur.xz, ahead, radius=self.cfg.pass_through_radius)
                    continue
            elif ready_to_jump and jump_here:
                d = distance(cur.xz, wp.xz)
                passing = jump_closest <= self.cfg.jump_pass_radius and d > jump_closest + 0.2
                if d <= self.cfg.jump_radius or passing:
                    self._jump_now(index)
                    self._last_jump = time.time()
                    if not flow_here:
                        self._wait_pillar_rise(wp, nxt, should_stop)
                    return "arrived", index
                jump_closest = min(jump_closest, d)

            if ready_to_jump:
                reached = self._reached_upto(cur.xz, index, cur.y)
                if reached >= index:
                    return "arrived", reached
            # 낙하 구간의 공중 지점은 그 높이까지 내려왔으면 지난 것이다 (수평 6m 안). 활강 수직 낙하는 지점 옆
            # 몇 m 를 그대로 내려가는데, 수평 1.5m 안을 기다리다 '진전 없음' 점프를 해서 활강이 끊겼다
            # (2026-12-01 01:34 145번: 수평 3.3m 로 지나쳐 점프 3번, 13초 허비).
            if drop_here and cur.y <= wp.y + 1.0 and distance(cur.xz, wp.xz) <= 6.0:
                return "arrived", index

            # 낙하 구간 (공중일 때만): 부유면 바로 끝내고(Q) 낙하 지점 위에 머물며 떨어진다 (검은 안개 요새 144->146).
            # 예전에는 지점 너머를 쫓으면서 2초마다 공격을 눌렀다 - 지점 둘레를 빙글빙글 돌며 부유 속도(초당 2.5m)로
            # 102m 를 40초에 걸쳐 내려왔고(2026-11-30 21:51), 땅(141번 발판 끝)에서도 공격만 하며 서 있었다.
            # 그 낙하 구간 근처(수평 25m 이내)에서 최대 20초만 쓴다.
            in_drop_zone = drop_here and distance(cur.xz, wp.xz) < 25.0
            if in_drop_zone and cur.y > wp.y + 8.0 and self.bridge is not None:
                now = time.time()
                if not drop_since:
                    drop_since = now
                if now - drop_since <= 20.0 and self._dive_tick(index, cur, drop_since):
                    continue

            # 길목의 몬스터는 잡고 가야 점수가 쌓인다. 그냥 지나치면
            # 보스를 잡아도 점수 미달로 실패 처리된다.
            # 단, 공중이거나 곧 뛰어야 하면 멈추지 않는다 - 공중에서 서면 스틱이 놓여 짧게 떨어지고,
            # 발판 위에서 서면 달리기가 풀려 다음 점프가 모자란다 (거울 속의 심판 56번 공중에서 14m 밖의
            # 적을 보고 섰다가 떨어졌다). 적은 착지해서 점프 구간을 벗어난 뒤에 잡는다.
            if (not self._in_jump_zone(cur.xz, index) and not self._flying_fast
                    and self._maybe_fight(cur.xz, should_stop)):
                steps_without_progress = 0
                best_dist = float("inf")
                if jump_armed:
                    self.bridge.jump_at_cancel()
                    jump_armed = False
                continue

            dist = distance(cur.xz, wp.xz)
            if dist < best_dist - self.cfg.stuck_progress or self._flying_fast or (
                    in_drop_zone and cur.y > wp.y + 6.0 and drop_since and time.time() - drop_since <= 20.0):
                best_dist = min(best_dist, dist)            # 빠르게 날거나 낙하 중이면 낀 것이 아니다 (공중에서 뛰지 않는다)
                steps_without_progress = 0
            else:
                steps_without_progress += 1

            if steps_without_progress >= self._stuck_limit():
                # 안 움직이는 이유가 두 가지다 — 벽/바닥에 낀 것과 전투 중인 것.
                # 전투 중인데 점프하거나 방향을 다시 재면 엉뚱한 짓이 된다
                # (오히려 적을 두고 도망간다). 그래서 적부터 확인한다.
                if self._maybe_fight(cur.xz, should_stop, force=True):
                    steps_without_progress = 0
                    best_dist = float("inf")
                    continue

                stuck_rounds += 1
                if stuck_rounds > self.cfg.max_stuck_rounds:
                    self.log(f"  [{wp.number}번] 도달 실패 - 건너뜁니다 (거리 {dist:.1f})")
                    return "skipped", index - 1

                if stuck_rounds == 1:
                    # 근처에 적이 없는데도 안 움직인다 = 지형에 낀 것이다.
                    # 턱이나 계단에 걸린 경우가 가장 흔하다. 일단 점프.
                    self.log(f"  [{wp.number}번] 진전 없음 (근처에 적 없음) "
                             "- 지형에 낀 것으로 보고 점프")
                    self._jump()
                elif self.bridge is not None:
                    # 브리지는 방향이 틀어질 일이 없으니 다시 잴 것도 없다. 한 번 더 뛴다.
                    self.log(f"  [{wp.number}번] 여전히 진전 없음 - 다시 점프")
                    self._jump()
                else:
                    self._recalibrate()

                steps_without_progress = 0
                best_dist = float("inf")
                continue

            aim = wp.xz
            if step_radius is not None and not pillar_here and not (jump_here and not use_jump_at):
                way = wp.xz - cur.xz
                if way.length < 0.3 and index > 0:
                    way = wp.xz - self.route.points[index - 1].xz
                if way.length > 1e-6:
                    aim = wp.xz + way.normalized() * self.cfg.pass_through_lead
            keys = self._step_toward(cur.xz, aim,
                                     radius=self.cfg.jump_radius * 0.3 if (jump_here and not use_jump_at)
                                     else step_radius)
            self._maybe_sprint(cur.xz, index)
            self._throttled_log(
                f"  -> {wp.number}/{last_number}번  거리 {dist:5.1f}  키 {'+'.join(keys)}"
            )

    # --- 메인 루프 ----------------------------------------------------------

    def run(self, should_stop: Callable[[], bool] = lambda: False) -> FollowResult:
        pos = self.api.wait_for_position(timeout=10.0)
        if pos is None:
            return FollowResult(False, 0, "좌표를 읽을 수 없습니다.")

        index = self._start_index(pos.xz)
        if index > 0:
            self.log(f"현재 위치에서 가장 가까운 "
                     f"{self.route.points[index].number}번부터 시작합니다.")

        total = len(self.route.points)
        skipped: List[int] = []
        self._fights = 0
        self._warp_failed = None
        self._rejumps = {}
        self._short_jump = None
        self._strict_until = -1
        self._scene0 = ""
        self._scene_polled = 0.0
        self._scene_off = 0
        if self.bridge is not None:
            try:
                self._scene0 = str(self.bridge.state().get("scene") or "")
            except BridgeError:
                self._scene0 = ""

        self._at_boss = False
        user_stop = should_stop
        boss_from = max(0, total - self.cfg.boss_check_last)
        boss_polled = [0.0]

        def should_stop() -> bool:
            # 사용자 중지 + (경로 끝 무렵이면) 보스방에 들어왔는지. 들어왔으면 지금 하던 이동을 멈추게 한다.
            if user_stop():
                return True
            if self._at_boss:
                return True
            if self.boss_arrived is None or self._cur_index < boss_from:
                return False
            now = time.time()
            if now - boss_polled[0] < 1.0:
                return False
            boss_polled[0] = now
            try:
                self._at_boss = bool(self.boss_arrived())
            except Exception:
                self._at_boss = False
            return self._at_boss

        def at_boss_result(index: int) -> FollowResult:
            left = [p.number for p in self.route.points[index:]]
            self.log(f"  [주행] 보스방에 들어왔습니다 - 남은 지점 {left[0]}~{left[-1]}번은 건너뛰고 보스전으로 넘어갑니다"
                     if left else "  [주행] 보스방에 들어왔습니다")
            return FollowResult(True, total, "완주 (보스방 도착)", skipped, self._fights)

        try:
            while index < total:
                self._cur_index = index
                if should_stop():
                    if self._at_boss and not user_stop():
                        return at_boss_result(index)
                    return FollowResult(False, index, "사용자 중지", skipped,
                                        self._fights)

                status, reached = self._goto(index, should_stop)

                if status == "stopped":
                    if self._at_boss and not user_stop():
                        return at_boss_result(index)
                    return FollowResult(False, index, "사용자 중지", skipped,
                                        self._fights)

                if status == "left":
                    self.log(f"  [주행] 던전 밖으로 나왔습니다 (scene {self._scene0} 이탈) - "
                             f"{self.route.points[index].number}번에서 이번 판을 접습니다")
                    return FollowResult(False, index, "던전 밖으로 나옴 (시간 초과/실패 송환)",
                                        skipped, self._fights)

                if status == "skipped":
                    skipped.append(self.route.points[index].number)
                    index += 1
                    continue

                if status == "teleported":
                    # 게임이 앞쪽으로 옮겨 놓았다. 그 사이 지점의 할 일(F 워프 등)은 이미 필요 없다.
                    self._spd_at = None
                    self._speed = 0.0
                    self._fast_told = False
                    self.log(f"  게임이 캐릭터를 앞쪽으로 옮겼습니다 - "
                             f"{self.route.points[index].number}~{self.route.points[reached - 1].number}번을 "
                             f"건너뛰고 {self.route.points[reached].number}번부터 갑니다")
                    index = reached
                    continue

                if status == "rejump":
                    num = self.route.points[reached].number
                    if not hasattr(self, "_rejumps"):
                        self._rejumps = {}
                    self._rejumps[num] = self._rejumps.get(num, 0) + 1
                    # 점프 지점으로 바로 가면 반대 방향으로 걸어 들어가며 뛴다. 몇 m 뒤 지점부터 다시 달려온다.
                    back = reached
                    pts = self.route.points
                    while (back > 0 and distance(pts[back - 1].xz, pts[reached].xz) <= 6.0
                           and not self.actions.get(pts[back - 1].number)):
                        back -= 1
                    self.log(f"  [{num}번] 점프가 짧았습니다 - 틈 앞에 내려선 것으로 보고 {pts[back].number}번으로 "
                             f"물러났다가 다시 뜁니다 ({self._rejumps[num]}번째)")
                    self._strict_until = reached - 1
                    index = back
                    continue

                if status == "teleported_back":
                    self._log_jump_trace("낙사 직전 점프", 2)
                    self._spd_at = None
                    self._speed = 0.0
                    self._fast_told = False
                    self._back_to = None
                    self.log(f"  떨어져서 뒤쪽에서 되살아났습니다 - {self.route.points[reached].number}번부터 "
                             f"다시 갑니다 (목표였던 {self.route.points[index].number}번으로 곧장 가지 않음)")
                    index = reached
                    continue

                # 스쳐 지나간 지점들도 순서대로 액션을 처리한다.
                for i in range(index, reached + 1):
                    self._do_action(self.route.points[i], should_stop)

                # 워프가 안 됐으면 여기서 끝낸다. 그냥 진행하면 원래 방에 남은
                # 채로 워프 저편의 좌표를 향해 걸어가 벽에 계속 비빈다.
                if self._warp_failed is not None:
                    if self._at_boss and not user_stop():
                        return at_boss_result(index)
                    if should_stop():
                        return FollowResult(False, index, "사용자 중지", skipped)
                    return FollowResult(False, index,
                                        f"{self._warp_failed}번 워프 실패",
                                        skipped, self._fights)

                self.log(f"  [{self.route.points[reached].number}번] 도착 "
                         f"({reached + 1}/{total})")
                index = reached + 1

            return FollowResult(True, index, "완주", skipped,
                                self._fights)

        finally:
            self._release()
