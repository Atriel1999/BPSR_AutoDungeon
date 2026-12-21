"""던전 진입 시퀀스.

    마을 포탈 앞 [F]           -> 극한 공간 창
    난이도 클릭 + 1인/2인 체크 -> 던전 입장
    입장 후 전진               -> [F] 장치 조사하기
    F                          -> 수식어 팝업 -> 던전 오픈
    그때부터 웨이포인트 주행

각 단계는 '눌렀으니 됐겠지'가 아니라 다음 화면이 실제로 떴는지 확인하고 넘어간다.
안 뜨면 정해진 횟수만큼 다시 시도하고, 그래도 안 되면 실패로 반환한다.
로딩 시간이 들쭉날쭉해서 고정 sleep으로 맞추면 반드시 언젠가 어긋난다.
"""

import time
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

from .keys import Keyboard
from .mouse import click as mouse_click
from .mouse import drag as mouse_drag
from .ui import (MASTER_DRAG_ATTEMPTS, MASTER_DRAG_X, MASTER_ROW_Y,
                 SOLO_CHECKBOX_DX_CANDIDATES, SOLO_CHECKBOX_SIZE)
from .vision import Match, Matcher
from .window import GameWindow, activate


@dataclass
class EntryConfig:
    solo: bool = True               # 1인/2인 체크 여부
    master_level: Optional[str] = None   # "1" / "6" (마스터 난이도일 때)
    cheerup_treat: bool = False          # 응원 간식 사용
    click_retries: int = 3
    window_timeout: float = 8.0     # 극한 공간 창이 뜨기까지
    load_timeout: float = 90.0      # 던전 창이 닫히기를 기다리는 최대 시간
    # 던전 창이 닫힌 뒤 실제 로딩이 끝날 때까지의 대기(초).
    # 창이 닫히는 건 로딩의 '시작'이지 완료가 아니다. 이걸 짧게 잡으면
    # 로딩 중에 W를 눌러 입력이 통째로 씹힌다.
    load_wait_sec: float = 20.0
    # 입장 후 장치 앞까지 전진하는 시간(초). 던전별로 다르다.
    # 화면에서 프롬프트가 뜨기를 기다리는 방식은 쓰지 않는다 — 프롬프트를
    # 못 잡으면 계속 달리거나 아예 안 움직이는 것처럼 보였다.
    walk_sec: float = 3.0
    # 직진으로 못 가는 던전은 이 좌표(x, z)로 찾아간다. 있으면 walk_sec 무시.
    enter_target: Optional[Tuple[float, float]] = None
    f_retries: int = 3              # 수식어 팝업이 뜰 때까지 F 재시도 횟수
    popup_timeout: float = 20.0
    # 클릭 전후로 이만큼 픽셀이 달라지면 '체크박스를 눌렀다'고 본다.
    # 체크 표시는 수십~수백 픽셀을 바꾸므로 이 정도면 충분히 낮고,
    # 마우스 커서나 미세한 애니메이션에 오검출될 만큼 낮지도 않다.
    checkbox_min_pixels: int = 20
    solo_checkbox_dx: Optional[int] = None   # 라벨 중심 기준 체크박스 오프셋
    # '던전 오픈' 후 실제로 움직일 수 있게 되기까지의 대기. 게임에 5초
    # 카운트다운이 있어서 그 전에 키를 넣으면 그냥 씹힌다.
    open_delay: float = 6.5
    # 파티원일 때: 파티장이 입장을 눌러 확인 팝업이 뜨기까지 기다리는 최대 시간.
    # 파티장 쪽 준비(간식, 난이도 선택)가 끝나야 뜨므로 넉넉히 준다.
    member_confirm_timeout: float = 300.0
    # 파티원일 때: 던전에 들어온 뒤 파티장이 시작을 누르기까지 기다리는 최대 시간.
    member_start_timeout: float = 180.0


class EntryError(RuntimeError):
    pass


class DungeonEntry:
    def __init__(self, window: GameWindow, matcher: Matcher, kb: Keyboard,
                 config: Optional[EntryConfig] = None, log: Callable = print,
                 api=None, navigate_to: Optional[Callable[[float, float], bool]] = None):
        self.window = window
        self.matcher = matcher
        self.kb = kb
        # 좌표 API. 전진이 실제로 먹혔는지 확인하는 용도라 없어도 동작한다.
        self.api = api
        # (x, z)로 이동하는 함수. 캘리브레이션과 추종기가 필요해서 runner가 넘겨준다.
        self.navigate_to = navigate_to
        self.cfg = config or EntryConfig()
        self.log = log
        # 체크박스 오프셋을 탐색으로 찾았다면 여기에 남긴다. 호출부가
        # 설정에 저장해서 다음부터는 한 번에 끝나게 한다.
        self.found_solo_dx: Optional[int] = None

    # --- 도우미 ------------------------------------------------------------

    def _click(self, x: int, y: int) -> None:
        # 클릭은 화면 좌표에 떨어진다. 게임이 뒤에 있으면 그 자리에 있는 다른 창을
        # 누르게 되므로, 누르기 직전에 게임을 앞으로 가져온다.
        activate(self.window.hwnd)
        sx, sy = self.window.rect.to_screen(x, y)
        mouse_click(sx, sy)

    def _drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        sx1, sy1 = self.window.rect.to_screen(x1, y1)
        sx2, sy2 = self.window.rect.to_screen(x2, y2)
        mouse_drag(sx1, sy1, sx2, sy2)

    def _click_match(self, name: str) -> bool:
        m = self.matcher.find(name)
        if not m:
            return False
        self.log(f"    클릭 {name} @창({m.x},{m.y}) 점수 {m.score:.3f}")
        self._click(m.x, m.y)
        return True

    def _solo_checkbox_region(self, label: Match, dx: int) -> Tuple[int, int, int, int]:
        half = SOLO_CHECKBOX_SIZE // 2
        cx = label.x + dx
        cy = label.y
        return (cx - half, cy - half, SOLO_CHECKBOX_SIZE, SOLO_CHECKBOX_SIZE)

    # --- 단계 --------------------------------------------------------------

    def step_town_portal(self, should_stop: Callable[[], bool]) -> None:
        """마을 포탈 앞에서 F -> 극한 공간 창.

        포탈 프롬프트 자체는 템플릿이 없어도 된다. F를 누른 결과로 극한 공간
        창(난이도 버튼)이 떴는지만 보면 충분하다.
        """
        self.log("[1/4] 마을 포탈에서 던전 창 열기")

        if self.matcher.find("town"):
            self.log("    마을 확인됨")

        for attempt in range(1, self.cfg.click_retries + 1):
            if should_stop():
                return
            if self.matcher.find("difficulty"):
                self.log("    던전 창이 이미 열려 있습니다")
                return
            self.log(f"    F 입력 ({attempt}회차)")
            self.kb.tap("f", duration=0.08)
            if self.matcher.wait_for("difficulty", timeout=self.cfg.window_timeout,
                                     should_stop=should_stop):
                self.log("    던전 창 열림 (난이도 버튼 확인)")
                return

        raise EntryError(
            "F를 눌렀지만 던전 창이 열리지 않았습니다.\n"
            "  → 포탈 앞에 서 있는지, 그리고 --dungeon/--difficulty가 "
            "이 던전과 맞는지 확인하세요."
        )

    def _solo_row_region(self, label: Match) -> Tuple[int, int, int, int]:
        """'1인/2인' 라벨 주변 가로 띠. 체크 상태 변화를 감시하는 영역.

        '다인 파티' 쪽은 포함하지 않는다 — 그쪽도 같이 바뀌므로 섞이면
        어느 체크박스가 변했는지 구분이 안 된다.
        """
        left = max(label.x - 140, 0)
        top = max(label.y - SOLO_CHECKBOX_SIZE, 0)
        return (left, top, (label.x + 30) - left, SOLO_CHECKBOX_SIZE * 2)

    def _ensure_solo_checked(self, should_stop: Callable[[], bool]) -> None:
        """1인/2인 체크박스를 체크한다. 기본값이 '다인 파티'라 매번 눌러야 한다.

        클릭은 토글이다. 그래서 **체크박스를 실제로 누른 순간 즉시 알아채고
        멈추는 것**이 무엇보다 중요하다. 전에는 24px 상자의 평균 밝기로
        판정했는데 체크 표시가 작아 평균이 0.7밖에 안 움직였고, 이미 눌러놓고도
        못 알아채서 후보를 계속 눌렀다(5~6번). 짝수 번 눌리면 원래대로,
        홀수 번이면 반대 상태로 끝나는 최악의 동작이었다.

        지금은 라벨 주변 가로 띠 전체를 픽셀 단위로 비교한다. 체크 표시가
        생기거나 사라지면 수십~수백 픽셀이 바뀌므로 놓칠 수가 없다.
        """
        label = self.matcher.find("solo_label")
        if not label:
            self.log("    경고: '1인/2인' 라벨을 못 찾았습니다. 체크를 건너뜁니다.")
            return

        row = self._solo_row_region(label)
        known = self.cfg.solo_checkbox_dx
        candidates = ([known] if known is not None else []) + [
            dx for dx in SOLO_CHECKBOX_DX_CANDIDATES if dx != known
        ]

        for dx in candidates:
            if should_stop():
                return

            box = self._solo_checkbox_region(label, dx)
            cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2

            before = self.matcher.gray(row)
            self._click(cx, cy)
            time.sleep(0.45)
            after = self.matcher.gray(row)
            changed, mean_delta = self.matcher.diff_pixels(before, after)

            hit = changed >= self.cfg.checkbox_min_pixels
            self.log(f"    dx={dx:>4}  변화 픽셀 {changed:>4}개 "
                     f"(밝기 {mean_delta:+.2f})" + ("  <- 체크박스" if hit else ""))

            if not hit:
                continue

            if mean_delta < 0:
                # 어두워졌다 = 표시가 사라졌다 = 원래 체크돼 있었다. 되돌린다.
                self.log(f"    이미 체크돼 있었습니다. 되돌립니다 (dx={dx})")
                self._click(cx, cy)
                time.sleep(0.45)

            self.found_solo_dx = dx
            self.log(f"    1인/2인 체크 완료 (dx={dx})")
            return

        self.log("    경고: 체크박스를 못 찾았습니다. 다인 파티 상태로 입장합니다.")

    def _find_master_step(self, level: str) -> Optional[Match]:
        for name in (f"master_{level}", f"master_{level}_alt"):
            m = self.matcher.find(name)
            if m:
                return m
        return None

    def _select_master_step(self, level: str) -> bool:
        """'도전 난이도' 캐러셀에서 해당 단계를 꺼내 누른다.

        이 줄은 한 번에 5개 정도만 보인다. 마스터를 처음 고르면 3,4,5쯤이
        보이는 상태라 1번은 왼쪽 밖에 있어서 클릭은커녕 화면에 잡히지도 않는다.
        1을 꺼내려면 줄을 오른쪽으로 끌어야 하고, 6은 반대로 왼쪽으로 끈다.

        1과 6만 다루는 이유: 1인/2인 체크가 활성화되는 단계가 이 둘뿐이다.
        그래서 마스터를 고른다는 건 곧 1단계로 갈지 6단계로 갈지를 고르는 것이다.
        """
        x1, x2 = MASTER_DRAG_X
        if level == "6":
            x1, x2 = x2, x1          # 6은 오른쪽에 있다 -> 왼쪽으로 끌어서 꺼낸다
        direction = "오른쪽" if x2 > x1 else "왼쪽"

        for attempt in range(MASTER_DRAG_ATTEMPTS + 1):
            m = self._find_master_step(level)
            if m:
                self.log(f"    마스터 {level}단계 발견 (점수 {m.score:.3f}) - 클릭")
                self._click(m.x, m.y)
                time.sleep(0.5)
                return True
            if attempt == MASTER_DRAG_ATTEMPTS:
                break
            self.log(f"    {level}단계가 안 보입니다. 난이도 줄을 {direction}으로 "
                     f"끕니다 ({attempt + 1}/{MASTER_DRAG_ATTEMPTS})")
            self._drag(x1, MASTER_ROW_Y, x2, MASTER_ROW_Y)
            time.sleep(0.5)

        self.log(f"    경고: 마스터 {level}단계를 못 찾았습니다. "
                 "기본 선택 상태로 진행합니다.")
        return False

    def step_select_and_enter(self, should_stop: Callable[[], bool]) -> None:
        """난이도 선택 + 1인/2인 체크 + 던전 입장."""
        self.log("[2/4] 난이도 선택 및 입장")

        if not self._click_match("difficulty"):
            raise EntryError("난이도 버튼을 찾지 못했습니다.")
        time.sleep(0.4)

        # 마스터 단계 선택. 실패해도 진행을 막지 않는다.
        if self.cfg.master_level:
            self._select_master_step(self.cfg.master_level)

        if self.cfg.solo:
            self._ensure_solo_checked(should_stop)

        self.log("    던전 입장 클릭")
        if not self._click_match("enter_dungeon"):
            raise EntryError("'던전 입장' 버튼을 찾지 못했습니다.")

    def step_cheerup_treat(self, should_stop: Callable[[], bool]) -> None:
        """응원 간식 사용.

            B -> 가방 -> 소비 아이템 탭(플라스크) -> 응원 간식 -> 사용 -> 가방 닫기

        어느 단계에서 실패하든 가방만 닫고 조용히 넘어간다. 간식은 있으면
        좋은 것이지 던전 진행의 전제가 아니다. 여기서 예외를 던지면 간식
        하나 때문에 파밍 전체가 멈춘다.
        """
        self.log("[간식] 응원 간식 사용")

        try:
            self.log("    B - 가방 열기")
            self.kb.tap("b", duration=0.08)

            tab = self.matcher.wait_for("bag_consumable", timeout=5.0,
                                        should_stop=should_stop)
            if not tab:
                self.log("    가방의 소비 아이템 탭을 못 찾았습니다. 건너뜁니다.")
                return
            self.log(f"    소비 아이템 탭 클릭 (점수 {tab.score:.3f})")
            self._click(tab.x, tab.y)
            time.sleep(0.7)

            treat = self.matcher.wait_for("cheerup_treat", timeout=4.0,
                                          should_stop=should_stop)
            if not treat:
                self.log("    응원 간식이 가방에 없습니다. 건너뜁니다.")
                return
            self.log(f"    응원 간식 클릭 (점수 {treat.score:.3f})")
            self._click(treat.x, treat.y)
            time.sleep(0.6)

            use = self.matcher.wait_for("use_item", timeout=4.0,
                                        should_stop=should_stop)
            if not use:
                self.log("    '사용' 버튼을 못 찾았습니다. 건너뜁니다.")
                return
            self.log(f"    '사용' 클릭 (점수 {use.score:.3f})")
            self._click(use.x, use.y)
            time.sleep(1.0)
            self.log("    응원 간식 사용 완료")

        finally:
            # 가방이 열린 채로 남으면 이후 F 입력과 템플릿 매칭이 전부 어긋난다.
            self.log("    가방 닫기")
            self.kb.tap("b", duration=0.08)
            time.sleep(0.6)
            if self.matcher.find("bag_consumable"):
                self.log("    B로 안 닫혔습니다. ESC로 재시도")
                self.kb.tap("esc", duration=0.08)
                time.sleep(0.6)

    def step_walk_to_device(self, should_stop: Callable[[], bool]) -> None:
        """로딩 대기 -> 정해진 시간만큼 전진 -> F."""
        self.log("[3/4] 던전 로딩 대기")

        # 던전 창(난이도 버튼)이 사라지면 '입장 처리는 됐다'는 뜻이다.
        # 다만 이건 로딩의 시작일 뿐 완료가 아니다.
        deadline = time.time() + self.cfg.load_timeout
        while time.time() < deadline:
            if should_stop():
                return
            if not self.matcher.find("difficulty"):
                break
            time.sleep(0.5)
        else:
            raise EntryError("던전 창이 닫히지 않았습니다 (입장 실패).")

        # 로딩 완료를 알려주는 확실한 화면 신호가 없어서 고정 시간으로 기다린다.
        wait = self.cfg.load_wait_sec
        self.log(f"    로딩 대기 {wait:.0f}초")
        remaining = wait
        while remaining > 0:
            if should_stop():
                return
            step = min(5.0, remaining)
            time.sleep(step)
            remaining -= step
            if remaining > 0:
                self.log(f"      {remaining:.0f}초 남음")
        self.log("    로딩 대기 완료")

        target = self.cfg.enter_target
        if target is not None:
            # 장치가 직진 경로에 없는 던전. 좌표로 찾아간다.
            if self.navigate_to is None:
                raise EntryError("좌표 이동 기능이 연결되지 않았습니다.")
            tx, tz = target
            self.log(f"    장치 좌표로 이동 (x={tx:.1f}, z={tz:.1f})")
            if not self.navigate_to(tx, tz):
                raise EntryError(f"장치 좌표({tx:.1f}, {tz:.1f})에 도달하지 못했습니다.")
            time.sleep(0.5)
        else:
            seconds = self.cfg.walk_sec
            self.log(f"    W {seconds:.1f}초 전진")

            before = self.api.position() if self.api else None
            self.kb.hold_for(["w"], seconds)
            time.sleep(0.5)   # 관성이 멎을 때까지
            after = self.api.position() if self.api else None

            # 실제로 움직였는지 좌표로 남긴다. 안 움직였다면 키 입력이 게임에
            # 전달되지 않은 것이므로 화면 인식 문제와 구분해서 봐야 한다.
            if before and after:
                moved = (after.xz - before.xz).length
                self.log(f"    이동 거리 {moved:.2f} "
                         f"({before.x:.1f},{before.z:.1f} -> "
                         f"{after.x:.1f},{after.z:.1f})")
                if moved < 0.3:
                    self.log("    경고: 거의 안 움직였습니다. 게임 창이 활성 "
                             "상태인지, 벽에 막히지 않았는지 확인하세요.")

        m = self.matcher.find("investigate")
        if m:
            self.log(f"    장치 조사 프롬프트 확인 (점수 {m.score:.3f})")
        else:
            self.log("    장치 조사 프롬프트는 못 봤지만 그대로 F를 눌러봅니다.")

        # F가 먹혔는지는 수식어 팝업이 뜨는지로 확인한다. 프롬프트 인식에
        # 의존하지 않고, 실패하면 그냥 다시 누른다.
        for attempt in range(1, self.cfg.f_retries + 1):
            if should_stop():
                return
            self.kb.tap("f", duration=0.08)
            if self.matcher.wait_for("open_dungeon", timeout=4.0,
                                     should_stop=should_stop):
                self.log(f"    F 입력 성공 ({attempt}회차)")
                return
            self.log(f"    수식어 팝업이 안 떴습니다. F 재시도 ({attempt}회차)")
            time.sleep(0.6)

        raise EntryError("F를 눌렀지만 수식어 팝업이 뜨지 않았습니다.\n"
                         f"  → 전진 시간({seconds:.1f}초)이 맞는지 확인하세요 "
                         "(dungeons.py 의 enter_walk_sec).")

    def step_open_dungeon(self, should_stop: Callable[[], bool]) -> None:
        """수식어 팝업에서 '던전 오픈'.

        앞 단계에서 이미 팝업이 뜬 것을 확인하고 넘어오지만, 한 번 더 본다.
        """
        self.log("[4/4] 수식어 팝업 처리")

        if not self.matcher.wait_for("open_dungeon", timeout=self.cfg.popup_timeout,
                                     should_stop=should_stop):
            raise EntryError("수식어 팝업의 '던전 오픈' 버튼이 안 보입니다.")

        for attempt in range(1, self.cfg.click_retries + 1):
            if should_stop():
                return
            if self._click_match("open_dungeon"):
                time.sleep(1.5)
                if not self.matcher.find("open_dungeon"):
                    self.log("    던전 오픈 완료")
                    # 게임에 5초 카운트다운이 있다. 그 전에 키를 넣으면 씹히고,
                    # 캘리브레이션이 '벽에 막혔다'고 오판한다.
                    self.log(f"    시작 카운트다운 대기 ({self.cfg.open_delay:.1f}초)")
                    time.sleep(self.cfg.open_delay)
                    return
            self.log(f"    팝업이 안 닫혔습니다. 재시도 ({attempt}회차)")
            time.sleep(0.8)

        raise EntryError("'던전 오픈'을 눌렀지만 팝업이 닫히지 않았습니다.")

    # --- 전체 -------------------------------------------------------------

    # --- 파티원 ------------------------------------------------------------

    def step_member_confirm(self, should_stop: Callable[[], bool]) -> None:
        """파티장이 입장을 누를 때까지 기다렸다가 '확인'을 누른다.

        파티원은 던전을 열 수 없다. 포탈에서 F를 누르지도, 난이도를 고르지도
        않는다. 파티장이 입장을 누르면 뜨는 확인 팝업만 눌러주면 같이 들어간다.
        """
        self.log("[파티원 1/2] 파티장의 입장 대기 - '확인' 팝업이 뜨면 누릅니다")
        m = self.matcher.wait_for("party_confirm", timeout=self.cfg.member_confirm_timeout,
                                  should_stop=should_stop)
        if should_stop():
            return
        if not m:
            raise EntryError("입장 확인 팝업이 뜨지 않았습니다 (파티장이 입장을 안 눌렀습니다).")

        # 눌렀는데 그대로 남아 있으면 클릭이 안 먹은 것이다. 몇 번 더 누른다.
        for attempt in range(1, self.cfg.click_retries + 1):
            self.log(f"    '확인' 클릭 (점수 {m.score:.3f}, {attempt}회차)")
            self._click(m.x, m.y)
            time.sleep(1.0)
            m = self.matcher.find("party_confirm")
            if not m:
                self.log("    입장 확인 완료")
                return
        raise EntryError("'확인'을 눌러도 팝업이 닫히지 않습니다.")

    def step_member_wait_start(self, should_stop: Callable[[], bool],
                               wait_started: Optional[Callable[[float], bool]]) -> None:
        """로딩을 기다리고, 파티장이 던전을 시작할 때까지 기다린다.

        던전 안의 시작 장치([F] 조사 -> 던전 오픈)는 파티장만 누를 수 있다.
        파티원은 건드리지 않고 시작되기를 기다린다.

        wait_started: timeout 안에 던전이 시작됐으면 True를 주는 콜백 (게임 내
        플러그인의 던전 진행 상태를 본다). 없으면 시작 여부를 알 방법이 없어서
        고정 시간만 기다린다.
        """
        self.log("[파티원 2/2] 던전 로딩 대기")
        wait = self.cfg.load_wait_sec
        self.log(f"    로딩 대기 {wait:.0f}초")
        remaining = wait
        while remaining > 0:
            if should_stop():
                return
            step = min(5.0, remaining)
            time.sleep(step)
            remaining -= step
            if remaining > 0:
                self.log(f"      {remaining:.0f}초 남음")

        if wait_started is None:
            self.log(f"    던전 시작 여부를 알 수 없어 {self.cfg.open_delay:.1f}초만 기다립니다 "
                     "(브리지 플러그인이 있으면 정확히 기다립니다)")
            time.sleep(self.cfg.open_delay)
            return

        self.log("    파티장이 던전을 시작할 때까지 대기")
        if wait_started(self.cfg.member_start_timeout):
            self.log("    던전 시작 확인")
        elif not should_stop():
            raise EntryError("파티장이 던전을 시작하지 않았습니다.")

    def run_member(self, should_stop: Callable[[], bool] = lambda: False,
                   wait_started: Optional[Callable[[float], bool]] = None) -> bool:
        """파티원으로 입장한다. 파티장의 run()에 대응한다."""
        activate(self.window.hwnd)
        try:
            if self.cfg.cheerup_treat:
                self.step_cheerup_treat(should_stop)
                if should_stop():
                    return False
            self.step_member_confirm(should_stop)
            if should_stop():
                return False
            self.step_member_wait_start(should_stop, wait_started)
            return not should_stop()
        finally:
            self.kb.release_all()

    def run_from_device(self, should_stop: Callable[[], bool] = lambda: False) -> bool:
        """이미 던전 안에 들어와 있을 때: 장치까지 가서 던전을 연다 (run()의 뒷부분).

        입장은 게임에 직접 요청해서 끝났는데 던전 시작만 안 먹었을 때 쓴다.
        로딩은 이미 끝난 상태라 로딩 대기는 건너뛴다.
        """
        activate(self.window.hwnd)
        saved = self.cfg.load_wait_sec
        self.cfg.load_wait_sec = 0.0
        try:
            self.step_walk_to_device(should_stop)
            if should_stop():
                return False
            self.step_open_dungeon(should_stop)
            return not should_stop()
        finally:
            self.cfg.load_wait_sec = saved
            self.kb.release_all()

    def run(self, should_stop: Callable[[], bool] = lambda: False) -> bool:
        activate(self.window.hwnd)
        try:
            if self.cfg.cheerup_treat:
                self.step_cheerup_treat(should_stop)
                if should_stop():
                    return False
            self.step_town_portal(should_stop)
            if should_stop():
                return False
            self.step_select_and_enter(should_stop)
            if should_stop():
                return False
            self.step_walk_to_device(should_stop)
            if should_stop():
                return False
            self.step_open_dungeon(should_stop)
            return not should_stop()
        finally:
            self.kb.release_all()
