"""UI 템플릿 정의.

템플릿 파일은 새로 만들지 않고 `pic/dungeonkr` (없으면 `pic/dungeon`)에
이미 있는 것을 그대로 쓴다.

region은 '이 UI가 뜰 수 있는 화면 영역'이다 (게임 창 기준 x, y, w, h, 1920x1080).
넉넉하게 잡되 화면 전체는 피한다. 좁힐수록 빠르고, 무엇보다 엉뚱한 곳에서 잡히는
오탐이 준다. 예를 들어 'LeaveDungeon.png'(나가기)는 화면 전체를 뒤지면
다른 메뉴의 나가기 버튼에도 걸린다.
"""

from typing import List, Optional

from .vision import Template

# --- 화면 영역 (1920x1080 기준) -------------------------------------------
REGION_DIFFICULTY = (0, 90, 440, 360)      # 극한 공간 창 좌측 난이도 버튼 3개
REGION_SOLO = (1420, 890, 340, 80)         # 1인/2인 · 다인 파티 체크박스 줄
REGION_ENTER = (1640, 950, 280, 90)        # 던전 입장 버튼 (매칭 입장 제외)
REGION_OPEN = (980, 850, 500, 130)         # 수식어 팝업의 던전 오픈 버튼
REGION_INTERACT = (1290, 515, 420, 100)    # [F] 상호작용 프롬프트
REGION_TOWN = (0, 215, 400, 70)            # 좌상단 지역명 (아스텔리즈)

# 1인/2인 체크박스는 '1인/2인' 라벨 왼쪽에 붙어 있다.
# 기본값이 '다인 파티'라서 매번 눌러줘야 한다.
#
# 정확한 오프셋을 스크린샷 눈대중으로는 못 맞췄다(-62로 눌렀더니 변화 없음).
# 그래서 라벨 왼쪽으로 후보를 훑으며 실제로 반응하는 지점을 찾는다.
#
# 이 탐색이 안전한 이유: 체크박스 줄(y≈930)과 '매칭 입장'/'던전 입장'
# 버튼 줄(y≈992)은 서로 다른 행이다. 라벨과 같은 y에서 왼쪽으로만 훑으므로
# 버튼에 닿지 않는다. 오른쪽(다인 파티 체크박스 방향)으로는 가지 않는다.
SOLO_CHECKBOX_SIZE = 24
# 후보 간격을 체크박스 크기(24)에 맞춰 넓혔다. 촘촘하면 같은 체크박스를
# 여러 번 누르게 된다 — 클릭이 토글이라 그러면 상태가 뒤집힌다.
SOLO_CHECKBOX_DX_CANDIDATES = [-52, -76, -28, -100, 0]


# --- 마스터 '도전 난이도' 캐러셀 -------------------------------------------
# 화면 하단 가운데의 동그란 단계 번호 줄. 한 번에 5개 정도만 보이고 좌우로
# 드래그해서 나머지를 꺼낸다 (1..N). 1인/2인 체크가 활성화되는 단계는 1과 6뿐이라
# 마스터를 고르면 둘 중 하나를 꺼내서 눌러야 한다.
#
# 실측(1920x1080): 원 지름 약 62, 중심 y=992, 좌우 간격 약 136.
REGION_MASTER_STEPS = (620, 950, 800, 88)   # 단계 번호 줄만
MASTER_ROW_Y = 992                          # 원들의 중심 y
MASTER_DRAG_X = (760, 1340)                 # 드래그 시작/끝 x (오른쪽으로 끌 때)
MASTER_DRAG_ATTEMPTS = 4                    # 이 횟수까지 끌어보고 포기


def master_templates(level: str) -> List[Template]:
    """마스터 1 / 6 선택 버튼.

    템플릿이 숫자 하나(16x22)라 화면 전체에서 찾으면 아무 데서나 걸린다.
    그래서 단계 번호 줄로 영역을 좁혔다. 이전에는 좌측 난이도 패널 영역
    (0, 90, 640, 560)을 보고 있었는데, 이 줄은 화면 하단 가운데라 애초에
    영역이 겹치지 않아 영영 못 찾는 상태였다.
    """
    return [
        Template(f"master_{level}", f"Master{level}Select.png", 0.90,
                 REGION_MASTER_STEPS, note=f"마스터 {level}단계 숫자"),
        Template(f"master_{level}_alt", f"Master{level}Select2.png", 0.90,
                 REGION_MASTER_STEPS, note=f"마스터 {level}단계 숫자 - 다른 상태"),
    ]


# 응원 간식 사용 순서:
#   B -> 가방 열림 -> 소비 아이템 탭(플라스크) -> 응원 간식 -> 사용
# 가방 UI가 화면 어디에 뜨는지 아직 확인 못 해서 region은 비워뒀다.
# 아이콘들이 형태가 뚜렷해서 전체 화면 매칭으로도 잡히긴 하지만,
# 위치를 알게 되면 좁히는 게 좋다.
TREAT_TEMPLATES: List[Template] = [
    Template("bag_consumable", "consumable.png", 0.85, None,
             note="가방의 소비 아이템 탭 (플라스크 아이콘)"),
    Template("cheerup_treat", "cheeruptreat.png", 0.85, None,
             note="응원 간식 아이템"),
    Template("use_item", "use.png", 0.85, None,
             note="사용 버튼"),
]


def entry_templates(dungeon_file_id: str, difficulty: str) -> List[Template]:
    """던전 진입에 필요한 템플릿.

    난이도 버튼은 던전마다 배경 아트가 다르다. 덕분에 이 템플릿 하나가
    '창이 열렸다' + '이 던전이 맞다' + '이 난이도다'를 동시에 보장한다.
    """
    return [
        Template("difficulty", f"{dungeon_file_id}_{difficulty}.png", 0.85,
                 REGION_DIFFICULTY,
                 note="난이도 버튼. 극한 공간 창이 열렸는지 판정도 겸한다"),

        Template("solo_label", "SingleDual.png", 0.85, REGION_SOLO,
                 note="'1인/2인' 라벨. 체크박스는 이 왼쪽"),

        Template("enter_dungeon", "Challenge.png", 0.85, REGION_ENTER,
                 note="던전 입장 버튼"),

        Template("investigate", "Investigate.png", 0.85, REGION_INTERACT,
                 note="[F] 장치 조사하기의 말풍선 아이콘"),

        Template("open_dungeon", "ChallengeInDungeon.png", 0.85, REGION_OPEN,
                 note="수식어 팝업의 던전 오픈 버튼"),

        Template("town", "Asterleeds.png", 0.80, REGION_TOWN,
                 note="좌상단 '아스텔리즈'. 마을에 있는지 확인용"),
    ]


# --- 던전 클리어 -----------------------------------------------------------
# 'LeaveDungeon.png'("나가기")는 던전을 제대로 클리어했을 때만 뜬다.
# 즉 이건 실패 신호가 아니라 성공 신호다. 보스방에 들어간 뒤 이 버튼이
# 뜨기를 기다리는 것이 '완료' 판정의 근거가 된다.
#
# region을 아직 좁히지 못했다. 클리어 화면을 확인하기 전까지는 화면 전체를
# 보되 임계값을 높이고 confirm()으로 연속 확인해서 오탐을 막는다.
CLEAR_TEMPLATES: List[Template] = [
    Template("dungeon_clear", "LeaveDungeon.png", 0.88, None,
             note="'나가기' 버튼. 클리어 성공 시에만 나타난다"),
    Template("town", "Asterleeds.png", 0.80, REGION_TOWN,
             note="마을 복귀 확인"),
]

# 보스 처치 후 '나가기'보다 먼저 뜨는 '다음 단계' 버튼.
# dungeonkr 에는 한국어판('다음 단계'), dungeon 에는 영문판('Next')이 들어 있고
# 디렉터리 폴백 순서(dungeonkr -> dungeon)가 알아서 맞는 쪽을 고른다.
NEXT_STAGE_TEMPLATES: List[Template] = [
    Template("next_stage", "DungeonCompleteNext.png", 0.85, None,
             note="'다음 단계' 버튼. 누르면 클리어까지 시간이 줄어든다"),
]

NEXT_STAGE_NAMES = [t.name for t in NEXT_STAGE_TEMPLATES]


# --- 던전 실패 / 강제 퇴장 -------------------------------------------------
# 'DungeonFail.png'("던전 나가기")는 실패 시 나타나는 버튼이다. 누르지 않아도
# 10~20초 뒤에 자동으로 마을로 송환된다. 그래서 이 버튼을 놓치더라도
# '마을에 도착했다'는 사실만으로 실패를 판정할 수 있다 (runner._wait_for_clear).
# 이 템플릿들은 판정을 앞당기는 용도이지, 유일한 근거가 아니다.
#
# 주의: 던전 안 HUD 좌상단에도 "던전 나가기 [P]"가 상시 표시된다. 글자 크기가
# 달라 단일 스케일 매칭에는 안 걸릴 가능성이 크지만, 영역을 화면 중앙 팝업
# 쪽으로 제한해서 확실히 배제한다.
REGION_POPUP = (500, 300, 920, 560)

FAILURE_TEMPLATES: List[Template] = [
    Template("dungeon_fail", "DungeonFail.png", 0.88, REGION_POPUP),
    Template("dungeon_failed", "DungeonFailed.png", 0.88, REGION_POPUP),
    Template("confirm_leave", "ConfirmLeave.png", 0.88, REGION_POPUP),
    Template("confirm_leave_instance", "ConfirmToLeaveInstance.png", 0.88, REGION_POPUP),
    Template("timeout_exit", "TimeoutExitDungeonConfirm.png", 0.88, REGION_POPUP),
]

FAILURE_NAMES = [t.name for t in FAILURE_TEMPLATES]


# --- 파티원 입장 확인 --------------------------------------------------------
# 파티장이 2인으로 던전 입장을 누르면 파티원 화면에 '확인' 버튼이 달린 팝업이 뜬다.
# 파티원은 이걸 눌러야 같이 들어간다. 버튼 모양은 직업 변경 확인과 완전히 같아서
# 그 템플릿(ConfirmClassChange.png)을 그대로 쓴다.
#
# 글자만 있는 흔한 버튼이라 다른 팝업의 '확인'에도 걸린다. 그래서 '파티원이고
# 입장을 기다리는 중'일 때만 찾는다 (entry.step_member_confirm).
PARTY_CONFIRM_TEMPLATES: List[Template] = [
    Template("party_confirm", "ConfirmClassChange.png", 0.88, REGION_POPUP,
             note="파티원 입장 확인 팝업의 '확인' 버튼"),
]


def boss_template(filename: str) -> Template:
    """보스 등장 확인용. 화면 어디에 뜰지 몰라 영역을 좁히지 않았다."""
    return Template("boss", filename, 0.80, None, note="보스 등장 확인")


def all_templates(dungeon_file_id: str, difficulty: str,
                  master_level: Optional[str] = None,
                  boss_image: Optional[str] = None,
                  next_stage: bool = False) -> List[Template]:
    out = entry_templates(dungeon_file_id, difficulty)
    if boss_image:
        out.append(boss_template(boss_image))
    if next_stage:
        out += NEXT_STAGE_TEMPLATES
    out += [t for t in CLEAR_TEMPLATES if t.name != "town"]   # town은 entry에 이미 있다
    out += FAILURE_TEMPLATES
    out += PARTY_CONFIRM_TEMPLATES
    out += TREAT_TEMPLATES
    if master_level:
        out += master_templates(master_level)
    return out
