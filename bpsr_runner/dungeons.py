"""던전별 설정.

여기 있는 값들은 게임을 직접 돌면서 알아낸 정보다 (기존 launcher.py에 흩어져
있던 것을 한곳에 모았다). 새 던전을 추가할 때 이 파일만 고치면 된다.

waypoint_actions: {웨이포인트 번호: 눌러야 할 키}
    'f' = 오브젝트 상호작용

주의: 여기에 'h'(자동공격)를 넣지 말 것. H는 토글이고, 주행 시작 직전에
runner가 이미 한 번 누른다. 웨이포인트에서 또 누르면 도로 꺼진다.
설정은 settings.auto_attack / auto_attack_key.
"""

from typing import Dict, NamedTuple, Optional, Tuple


class Dungeon(NamedTuple):
    file_id: str            # waypoints/<file_id>_<difficulty>.json
    name_kr: str
    season: str
    waypoint_actions: Dict[int, str] = {}
    arrive_radius: Optional[float] = None   # 기본값(1.5)과 다를 때만 지정

    # 액션(F)을 눌렀을 때 워프하는 웨이포인트 번호들.
    # 워프하면 시점이 통째로 바뀌어서 basis(forward/right)가 못 쓰게 된다.
    # 이 번호들은 (1) [F] 말풍선 프롬프트가 뜬 걸 확인하고 누르고,
    # (2) 좌표가 실제로 튀었는지로 워프를 확인하고 (안 됐으면 다시 누른다),
    # (3) 이동 가능해지면 재캘리브레이션한다.
    # 단순 상호작용(문 열기 등)처럼 시점이 안 바뀌는 F는 넣지 말 것 — 그냥 느려진다.
    warp_waypoints: Tuple[int, ...] = ()

    # 던전 입장 후 '장치 조사하기'가 있는 곳까지 앞으로 가는 시간(초).
    # 던전마다 입구에서 장치까지 거리가 다르다.
    enter_walk_sec: float = 3.0

    # 장치가 직진 경로에 없는 던전은 좌표로 찾아간다. (x, z) — y는 높이라 안 쓴다.
    # 지정하면 enter_walk_sec 대신 이쪽을 쓴다.
    enter_target: Optional[Tuple[float, float]] = None

    # 보스방에 들어가면 컷신이 재생된다. 그동안은 키 입력이 씹히므로
    # 전진하기 전에 기다려야 한다. 건너뛸 수 있는 컷신은 브리지가 게임에 직접
    # 스킵을 시킨다 (settings.skip_cutscenes). 예전에는 ESC를 눌렀는데, 컷신이 이미
    # 끝난 뒤면 게임 메뉴가 열리는 위험이 있어 없앴다.
    boss_cutscene_sec: float = 5.0

    # 보스방에 워프로 들어가는 던전. 컷신 대기가 끝난 뒤, 교전 지점으로
    # 움직이기 전에 방향을 다시 잰다 (워프로 시점이 바뀌어 있다).
    boss_recalibrate: bool = False

    # 컷신이 끝난 뒤, 보스와 교전이 시작될 때까지 앞으로 더 가야 하는
    # 던전이 있다. 몇 초간 W를 누를지.
    boss_approach_sec: float = 0.0

    # 교전 지점 좌표 (x, z). boss_approach_sec 과 함께 쓰면
    # 'W로 몇 초 전진한 뒤 이 좌표로 이동' 순서로 실행된다.
    boss_target: Optional[Tuple[float, float]] = None

    # boss_target 으로 '언제' 갈지.
    #   False(기본): 교전을 시작하자마자 간다. 그 자리에 서야 보스가 깨어나는 던전용.
    #   True       : 먼저 보스와 싸우다가, 보스에게 피해가 더 안 들어가기 시작하면 간다.
    #                싸우는 도중에 정해진 자리로 가야 다음으로 넘어가는 보스용
    #                (그 전에 가버리면 싸우지 않고, 안 가면 HP가 멈춘 채로 계속 서 있다).
    boss_target_when_stalled: bool = False
    # 위에서 '피해가 멈췄다'고 볼 때까지의 시간(초). 짧을수록 빨리 출발한다.
    # 너무 짧으면 보스가 잠깐 물러난 틈에도 가버리고, 길면 늦어서 죽는다.
    # 안개 속 사냥터 실측(2026-10-10 기록): 피해가 멈추고 10.4초 뒤에 즉사 공격이
    # 들어온다. 가운데에서 나무까지 걷는 데 5~6초가 걸리므로 여유가 4초쯤뿐이다.
    # 7초, 2.5초(+ 턱에 걸려 6초)로 두 번 죽었다. 일찍 가서 생기는 손해는 다시
    # 돌아와 싸우는 몇 초뿐이라 짧게 둔다.
    # 이건 예비 신호다. 게임이 즉사 패턴 예고를 주면(bridge.boss_cd) 그걸 먼저 본다.
    boss_stall_sec: float = 1.5

    # 보스를 잡으면 '나가기'보다 먼저 '다음 단계' 버튼이 뜬다. 모든 던전 공통.
    # 눌러주면 클리어까지 걸리는 시간이 줄어든다.
    has_next_stage: bool = True

    # 보스방에 들어가면 게임이 자동공격을 꺼버리는 던전. 전진하기 전에 다시 켠다.
    # H는 토글이라, 안 꺼지는 던전에서 누르면 오히려 그때 꺼진다.
    # 그래서 기본은 끄고, 실제로 꺼지는 것이 확인된 던전에만 켠다.
    boss_reapply_auto_attack: bool = False
    # 보스 등장을 확인할 이미지 (pic/). 있으면 이게 잡힐 때까지 잠깐 기다린 뒤
    # 전진한다. 없으면 주행 완료 직후 바로 전진한다.
    boss_image: Optional[str] = None
    # 잡몹 처치 점수가 다 차면 게임이 보스방으로 저절로 옮겨 주는 던전: (지금 값, 최댓값) 의 던전 변수 이름.
    # 이게 있으면 워프 지점에서 F 를 누르지 않는다 (녹화기는 위치가 튀면 F 워프로 찍지만 이 던전엔 F 가 없다).
    # 남은 적을 잡으며 옮겨질 때까지 기다리고, 끝내 안 옮겨지면 그 판을 접는다.
    # (게임: Z.ContainerMgr.DungeonSyncData.dungeonVar.dungeonVarData 의 name/value)
    warp_goal: Optional[Tuple[str, str]] = None
    # 다 차면 판이 실패하는 게이지 (지금 값, 최댓값) 의 던전 변수 이름. 기다리는 동안 로그에 같이 보여준다.
    fail_gauge: Optional[Tuple[str, str]] = None
    # 길목 전투에서 가까운 적보다 먼저 잡을 적 이름(일부). 근처에 있으면 그쪽으로 먼저 가서 바짝 붙는다.
    fight_priority: Tuple[str, ...] = ()
    # 보스전 중 기믹 F(필드 오브젝트) -> 추가 스킬(~) 연타로 처리하는 던전 (예: 미망・검은 안개 요새).
    boss_gimmick_f_tilde: bool = False
    # 보스 무적(피해 멈춤) 시 기믹 F 를 찾으러 갈 필드 중앙 좌표 (x, z).
    boss_gimmick_center: Optional[Tuple[float, float]] = None
    # 기믹 F -> ~ 연타가 끝난 직후 전투하지 않고 팬텀 대시(E)로 빠르게 이동할 안전 좌표 (x, z).
    boss_gimmick_escape: Optional[Tuple[float, float]] = None
    # 기둥 F 를 누를 조건: (버프 번호, 최소 층, F 버튼 번호). 덴벨 보스전은 내 '허식 침식'(881613) 이 80 이상일 때
    # 기둥 정화(버튼 1003)를 눌러야 한다 (사용자, 2026-12-01). 없으면 도착하자마자 누른다.
    boss_pillar_buff: Optional[Tuple[int, int, int]] = None
    # 반쪽 장판 패턴 (덴벨 '허식 반멸 사역', 사용자 그림 2026-12-01): 보스바 예고(dbm 이름)가 끝나면 보스가 무적이 되어
    # 한쪽 변의 가운데(spots[i])로 가서 그쪽 반(pillars[i] 가 있는 반, 탱커 쪽)을 친다. 가운데에 '허식 장벽'.
    # 그 사이에 장벽을 넘어 반대쪽 기둥으로 가는 게 정답. pillars 와 spots 는 같은 순서 (spots[i] = pillars[i] 쪽을 침).
    boss_half: Optional[Tuple[str, Tuple[Tuple[float, float], ...], Tuple[Tuple[float, float], ...]]] = None
    # Walk after the boss by its live position between the patterns, and go to a pillar only when the buff of
    # boss_pillar_buff reaches this many layers (needs boss_half for the pillar spots). None = the old way.
    boss_follow_pillar_at: Optional[int] = None
    # 구슬을 장판에 넣는 기믹 (윌다 '헤루가의 그림자', 사용자 설명 2026-12-15): (구슬 base_id, 장판 base_id).
    # 둘 다 게임 개체 목록(EntityDict)의 EntDummy 다. 구슬 위에 서면 구슬이 따라오고, 장판 위에서 구슬이 사라질 때까지 기다린다.
    boss_orb_pool: Optional[Tuple[Tuple[int, ...], int]] = None   # ((구슬 base_id 들 - 마스터 색 바뀐 것 포함), 장판)


DUNGEONS: Dict[str, Dungeon] = {
    # --- 시즌 4 ---
    # 시즌 4 부터는 노멀이 없어지고 하드로 합쳐졌다. 난이도는 하드 / 마스터 1~20.
    # 이름은 게임 표(DungeonsTableMgr)의 것 그대로다. 경로와 보스 값은 아직 없다 -
    # 녹화하고 돌려 보면서 채운다 (2026-11-19).
    # 순서는 게임의 던전 목록 순서 그대로다 (사용자 스크린샷, 2026-11-19). 패널도 이 순서로 보여준다.
    # 발판 섬들의 잡몹을 잡아 추적 퀘스트 0/420 을 채우면 보스방으로 저절로 옮겨진다 (사용자 설명, 2026-11-19).
    # 게임 변수 affix_value / affix_value_max(420). stage1jindu / stage1jinduMax(300)는 다 차면 판이 실패하는
    # 게이지다 (사용자 설명 - 얼음 속 보스가 에너지를 다 흡수하면 실패). 시간이 갈수록 찬다.
    "MirrorJudgment": Dungeon("MirrorJudgment", "거울 속의 심판", "4",
                              warp_goal=("affix_value", "affix_value_max"),
                              fail_gauge=("stage1jindu", "stage1jinduMax")),
    # 보스방에 들어가면 보스 쪽으로 2초 나아가야 교전이 시작된다 (사용자 설명, 2026-11-21).
    # 보스는 HP 30~20% 에서 다른 섬으로 날아간다 - 그때 뜨는 '부유' F 는 runner._follow_moved_boss 가 처리한다.
    "MirageDragonClaw": Dungeon("MirageDragonClaw", "미망・거룡의 발톱", "4",
                                boss_approach_sec=2.0),
    # 길목에 '아직 자라지 않은 환상꽃'(몬스터 6611039)이 있으면 그걸 먼저 잡아야 한다 (사용자, 2026-11-24).
    # F 지점은 'NPC 부르기 -> 30~40초 이벤트 -> 만진다(워프)' 순서라 follower 가 이벤트를 기다린다 (warp_event_wait).
    "DesolateGarden": Dungeon("DesolateGarden", "황폐한 정원", "4",
                              fight_priority=("아직 자라지 않은 환상꽃",),
                              # 윌다 '헤루가의 그림자'(예고 0초에 브레이크가 안 나면): 초록 구슬 884640 -> 파란 장판 884642.
                              # 안 넣으면 보스가 '분출'로 피해를 거의 안 받고, 세 번째(광폭) 끝에 전멸한다 (2026-12-15 20:27).
                              boss_orb_pool=((884640, 884668, 884669, 884670, 884671), 884642)),
    "MirageMoonveilWilds": Dungeon("MirageMoonveilWilds", "미망・빛이 흐르는 들판", "4"),
    "MirageDarkMistFortress": Dungeon("MirageDarkMistFortress", "미망・검은 안개 요새", "4",
                                      boss_gimmick_f_tilde=True,
                                      boss_gimmick_center=(551.4, -131.2),
                                      boss_gimmick_escape=(563.22, -152.64),
                                      # 침식은 3씩 오르다 80 을 넘는 순간 바로 떨어져서 80 이상은 보이지 않는다
                                      # (2026-12-01 매 프레임 확인: 최고 78; 예전 77->60, 79->62). 떨어지기 직전인
                                      # 77 이상에서 누른다 (사용자 기준 '80 이상'과 같은 순간).
                                      # Master 1 rises in steps of 5 and never showed more than 75, so 77 was never
                                      # reached: 39 waits, 0 presses in the logs up to 2027-01-01.
                                      # Next to the pillar it no longer rises (left at 70, arrived with 60-75), so
                                      # leave at boss_follow_pillar_at and press on arrival from this many up.
                                      boss_pillar_buff=(881613, 50, 1003),
                                      boss_follow_pillar_at=70,
                                      # 기둥: 위 (563.22,-152.64) / 아래 = 장면 개체 2151 (541.4,-107.4) 에서 중앙 쪽 1.7m.
                                      # 보스 자리: 위 기둥 쪽은 실측 (546.2,-149.0) 두 번; 아래 기둥 쪽은 중앙 대칭 추정.
                                      boss_half=("반멸", ((563.22, -152.64), (542.1, -109.0)),
                                                 ((546.25, -148.6), (559.07, -113.04)))),
    "FarSkyAltar": Dungeon("FarSkyAltar", "먼 하늘의 신단", "4"),

    # --- 시즌 3 ---
    "CursedRadiantTomb": Dungeon(
        "CursedRadiantTomb", "저주받은 무덤", "3",
        enter_walk_sec=0.7,
        boss_approach_sec=3.0, boss_image="CursedRadiantTomb_Boss.png",
    ),
    "MechFacility": Dungeon(
        "MechFacility", "기계화 처리소", "3",
        # 장치가 입구 정면이 아니라 옆쪽에 있어서 직진으로는 못 간다.
        enter_target=(255.0, -60.0),
        # 보스 이미지 템플릿이 pic/ 에 없어서 확인 없이 바로 전진한다.
        # 보스방 입구에서 교전 지점까지 거리가 멀어 6초가 필요하다.
        boss_approach_sec=6.0,
    ),
    "VoidTinasMindrealm": Dungeon(
        "VoidTinasMindrealm", "침식・티나의 정신 세계", "3",
        # 장치가 입구 바로 앞이라 조금만 가면 된다.
        enter_walk_sec=0.5,
        # 65번은 마지막 지점이고, 여기서 F를 누르면 보스방으로 들어간다.
        # 그래서 주행 완료 = 보스방 진입이고, 컷신 뒤 전진이 이어진다.
        waypoint_actions={13: "f", 62: "f", 65: "f"},
        # 13, 62, 65번의 F는 전부 워프다 (좌표가 360 이상 튄다). 워프하면 시점이
        # 바뀌어서 그대로 두면 엉뚱한 방향으로 걸어간다. 그래서 다시 캘리브레이션한다.
        # 65번은 보스방행이라 컷신 때문에 여기서 못 재고, boss_recalibrate가 맡는다.
        warp_waypoints=(13, 62, 65),
        # 교전 지점이 정면이 아니라 특정 좌표다. 거기 서야 보스가 활성화된다.
        boss_target=(2.25, -0.46),
        # 보스방에 워프로 들어가므로 컷신 뒤에 방향을 다시 잰다.
        boss_recalibrate=True,
    ),
    "MistveilHuntingGround": Dungeon(
        "MistveilHuntingGround", "안개 속 사냥터", "3",
        # 장치가 직진 경로에 없어서 좌표로 찾아간다.
        enter_target=(-415.0, -1.0),
        # 3초 전진해 교전을 시작한다. 보스는 가운데에서 싸우다가 HP가 34%쯤에서
        # 더 안 깎이는데(실측), 그때 나무(아래 좌표)로 가야 다음으로 넘어간다.
        # 처음부터 나무로 가면 싸움이 안 되고, 안 가면 가운데에 계속 서 있게 된다.
        boss_approach_sec=3.0,
        boss_target=(-239.76, -140.53),
        boss_target_when_stalled=True,
    ),
    "VoidToweringRuin": Dungeon(
        "VoidToweringRuin", "침식・거탑 유적", "3",
        enter_walk_sec=1.0,
        boss_approach_sec=6.0,
        # 이 던전은 보스방에 들어가면 자동공격이 꺼지도록 되어 있다.
        boss_reapply_auto_attack=True,
    ),
    "SeaRingedReef": Dungeon(
        "SeaRingedReef", "환해 암초 지대", "3",
        enter_walk_sec=1.0,
        # 115번(마지막 지점)에서 F를 눌러야 보스방으로 들어간다.
        waypoint_actions={115: "f"},
        boss_approach_sec=4.0,
    ),

    # --- 시즌 2 ---
    "DepthsofDecay": Dungeon("DepthsofDecay", "쇠락의 심연", "2"),
    "RockSerpentLair": Dungeon("RockSerpentLair", "바위뱀 소굴", "2"),
    "WraithShrine": Dungeon(
        "WraithShrine", "황령 제단", "2",
        # 38번 지점에서 정지 후 F 상호작용
        waypoint_actions={38: "f"},
        boss_approach_sec=3.0, boss_image="WraithShrineBoss.png",
    ),
    "SoundlessCity": Dungeon(
        "SoundlessCity", "소리 없는 도시", "2",
        boss_approach_sec=5.0, boss_image="SoundlessCityBoss.png",
    ),
    "DevourerCage": Dungeon(
        "DevourerCage", "빛을 삼키는 감옥", "2",
        waypoint_actions={9: "f", 10: "f", 27: "f", 39: "f"},
    ),
    "IllusoryMoonveilWilds": Dungeon("IllusoryMoonveilWilds", "환상의 빛이 흐르는 들판", "2"),

    # --- 시즌 1 ---
    "GoblinLair": Dungeon("GoblinLair", "고블린 소굴", "1"),
    "TinasMindrealm": Dungeon("TinasMindrealm", "티나의 정신 세계", "1"),
    "ToweringRuin": Dungeon("ToweringRuin", "솟아오른 유적", "1"),
    "KanamiaTrial": Dungeon("KanamiaTrial", "카나미아 시련", "1"),
    "DragonClawValley": Dungeon("DragonClawValley", "용발톱 계곡", "1"),
    "DarkMistFortress": Dungeon("DarkMistFortress", "암흑 안개 요새", "1"),
}

DIFFICULTIES = ("Normal", "Hard", "Master")


def find(name: str) -> Optional[Dungeon]:
    """file_id 또는 한글 이름 일부로 던전을 찾는다."""
    if name in DUNGEONS:
        return DUNGEONS[name]
    lowered = name.lower()
    for d in DUNGEONS.values():
        if d.file_id.lower() == lowered or lowered in d.name_kr:
            return d
    return None
