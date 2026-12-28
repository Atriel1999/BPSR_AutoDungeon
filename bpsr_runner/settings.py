"""봇 설정 + 저장/복원.

게임 안 패널에서 고른 값을 담고 JSON으로 남긴다. 다음에 켤 때 마지막 설정으로 시작한다.
"""

import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from typing import List, Optional

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "settings.json")
# One program serves both clients, but each game keeps its own settings (shop list, queue, run tab, switches).
# settings.json is what 0.2.5 and older used for both: a game's first start copies it, and it stays as it was.
_SAVE_LOCK = threading.Lock()


def game_kind(game_dir: str) -> str:
    """Which client a game folder belongs to. By kind, not by path: the official client's folder name
    carries its version (release_4.7) and would lose the settings at every game update."""
    parts = os.path.normcase(os.path.abspath(game_dir)).split(os.sep)
    return "steam" if "steamapps" in parts else "official"


def game_path(kind: str) -> str:
    return os.path.join(os.path.dirname(CONFIG_PATH), f"settings_{kind}.json")


@dataclass
class BotSettings:
    season: str = "3"
    dungeon: str = "CursedRadiantTomb"   # file_id
    difficulty: str = "Normal"           # Normal / Hard / Master
    master_level: Optional[str] = None   # "1" / "6" (난이도가 Master일 때만)
    cheerup_treat: bool = False          # 응원 간식 사용
    # 공명 인장(시즌 엘리트 포인트)이 200개가 되면 판과 판 사이에 엘리트 상점에서 산다 (shop.py).
    seal_shop: bool = True
    # 공명 인장으로 살 물건 (상점 상품 이름). 패널의 '구매 목록' 창에서 체크한 것만 산다 (사용자, 2026-12-16).
    # None = 아직 안 골랐다 -> 예전 순서(shop.LEGACY_PICKS)대로.
    shop_items: Optional[List[str]] = None
    # 구매 목록 프리셋 3개 {"name": 이름, "items": 상품 이름 목록 또는 None(빈 프리셋)} 과 지금 고른 번호.
    shop_presets: List[dict] = field(default_factory=lambda: [
        {"name": f"프리셋 {i + 1}", "items": None} for i in range(3)])
    shop_preset: int = 0
    # 파티원이 한 판 돌 때 파티장 표시에서 읽은 마스터 단계 (웨이포인트 파일 고르기에만 쓴다. 저장 안 해도 됨)
    route_level: Optional[str] = None
    # 구매 목록 창에서 ▲▼로 정한 우선순위 (상품 이름 순서). 비어 있으면 기본 순서.
    shop_order: List[str] = field(default_factory=list)
    # {unlimited item name: how many to buy in total}. Missing = 1.
    shop_counts: dict = field(default_factory=dict)
    # {unlimited item name: how many were bought so far}. Once it reaches the count the item is passed over.
    # Unchecking and checking the item again (or loading a preset) starts over.
    shop_bought: dict = field(default_factory=dict)
    # 던전 시작 전에 고를 서약 (시즌 4 던전의 기둥 다섯 개): 치명타/행운/속공/숙련/만능. 빈 값 = 고르지 않음.
    oath: str = ""

    # Dungeon queue (reserve tab), run top to bottom. Each entry:
    # {"dungeon", "difficulty", "level", "route", "count" (0 = no limit), "target" (None or see loot.py), "done", "state"}
    queue: List[dict] = field(default_factory=list)
    # Set while a queue entry with a target runs: the runner ends when such equipment drops.
    loot_target: Optional[dict] = None

    # 목표 '완료' 횟수. 실패한 시도는 여기에 안 센다 — 완료 5회를 목표로 하면
    # 중간에 두 번 실패해도 완료 5회를 채울 때까지 계속 돈다.
    # repeat_limited=False면 횟수 제한 없이 중지할 때까지 계속 돈다.
    repeat_limited: bool = True
    repeat_count: int = 1
    # 연속으로 이만큼 실패하면 중단한다. 이게 없으면 뭔가 잘못됐을 때
    # 영원히 재시도한다.
    max_consecutive_failures: int = 3

    # 웨이포인트 주행이 끝난 뒤(보스방 도착) '나가기' 버튼이 뜰 때까지 기다리는
    # 최대 시간(초). 보스전 길이에 맞춰야 한다.
    clear_timeout_sec: int = 900

    # 던전 입장 후 로딩 대기(초). 로딩 중에는 키 입력이 씹히므로 넉넉히 준다.
    load_wait_sec: float = 20.0
    # 던전을 나와 마을로 돌아갈 때의 로딩 대기(초). 입장할 때와 마찬가지로
    # 로딩이 있고, 그동안은 화면도 조작도 믿을 수 없다. 지역명이 먼저 보여도
    # 실제로 움직일 수 있는 건 그 뒤라, 이걸 안 주면 다음 회차가 포탈 앞에서
    # F를 눌러도 씹힌다.
    town_load_wait_sec: float = 15.0
    solo: bool = True                    # 1인/2인 체크
    auto_enter: bool = True              # 마을에서 자동 진입

    # 주행 시작 직전에 자동공격을 켠다. H는 토글이라 딱 한 번만 눌러야 한다.
    auto_attack: bool = True
    auto_attack_key: str = "h"

    # 보스방까지 가는 길의 몬스터를 잡고 간다. 킬 점수가 모자라면 보스를
    # 잡아도 실패 처리되기 때문이다. 근처에 살아있는 적이 있으면 멈춰서
    # 자동공격으로 처리한 뒤 다시 출발한다. (적 목록은 플러그인 /enemies)
    fight_on_route: bool = True
    fight_radius: float = 15.0       # 이 안에 적이 있으면 전투로 본다

    # 이동 방식.
    #   "auto" : 게임 안에 Stellar.BotBridge 플러그인이 떠 있으면 그걸로 걷는다
    #            (키 입력 없음, 캘리브레이션 불필요). 없거나 이상하면 키 입력으로 돌아간다.
    #   "keys" : 항상 WASD 키 입력 (기존 방식).
    move_backend: str = "auto"

    # 이동할 때 달리기 모드를 쓴다 (Shift / 우클릭으로 들어가는 것). 걷는 속도로 가고 있으면
    # 대시를 한 번 넣어 달리게 한다. 브리지로 걸을 때만 된다 (키 입력 없이 넣는다).
    sprint: bool = True

    # 파티에서의 역할. 파티장만 던전을 열 수 있어서 입장 흐름이 갈린다.
    #   "auto"   : 브리지 플러그인이 알려주는 대로 (파티가 아니면 파티장처럼 혼자 연다)
    #   "leader" : 포탈 -> 난이도 -> 입장 -> 던전 안 시작 장치까지 직접 한다
    #   "member" : 파티장이 입장하면 뜨는 '확인'만 누르고, 던전 시작을 기다린다
    # 브리지가 없으면 auto는 역할을 알 수 없어 leader로 동작한다.
    party_role: str = "auto"
    # 파티원일 때: 파티장이 던전에 들어가면 뜨는 확인을 알아서 받아주고 따라 돈다.
    # 패널의 "던전 입장 자동 확인" 스위치 (member.MemberLoop).
    member_auto_confirm: bool = False

    # 던전 입장 · 던전 시작 · 나가기 · 자동전투를 클릭/키 대신 게임에 직접 시킨다.
    # 브리지 플러그인이 있을 때만 쓰이고, 어느 하나가 안 먹으면 그 동작만 기존
    # 클릭/키 방식으로 돌아간다.
    use_game_actions: bool = True
    # 스킵할 수 있는 컷신/대화가 뜨면 건너뛴다 ([F]를 길게 눌러 스킵한 것과 같다).
    skip_cutscenes: bool = True

    # 1인/2인 체크박스가 '1인/2인' 라벨 중심에서 몇 픽셀 왼쪽에 있는지.
    # 한 번 찾아내면 여기에 저장해서 다음부터는 바로 쓴다 (None이면 탐색).
    solo_checkbox_dx: Optional[int] = None

    # 던전·난이도마다 고른 경로 파일 {"<던전>_<난이도>": "파일 이름"} (routes.py). 없으면 내 녹화.
    routes: dict = field(default_factory=dict)
    # 공유 서버에서 이 PC를 알아보는 번호 (내가 올린 경로만 지울 수 있게). 처음 쓸 때 만든다.
    device_id: str = ""

    # --- 표시용 ------------------------------------------------------------

    @property
    def goal(self) -> int:
        """목표 완료 횟수. 0이면 무제한."""
        return self.repeat_count if self.repeat_limited else 0

    @property
    def difficulty_label(self) -> str:
        base = {"Normal": "노멀", "Hard": "하드", "Master": "마스터"}[self.difficulty]
        if self.difficulty == "Master" and self.master_level:
            return f"{base} {self.master_level}"
        return base

    # --- 저장/복원 ----------------------------------------------------------

    path = CONFIG_PATH          # not a field (no annotation): the file this object is saved to

    def save(self, path: Optional[str] = None) -> None:
        path = path or self.path
        text = json.dumps(asdict(self), indent=2, ensure_ascii=False)
        tmp = f"{path}.{os.getpid()}.tmp"
        with _SAVE_LOCK:                # the panel and the runner thread both save
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, path)   # never leaves a half-written file behind
            except OSError:             # somebody (antivirus) holds the file for a moment: write it in place
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)

    @classmethod
    def load_for_game(cls, game_dir: str) -> "BotSettings":
        """This game's settings. The first time they start as a copy of the shared settings.json.
        device_id stays common, or one game could not take down what the other uploaded."""
        path = game_path(game_kind(game_dir))
        base = cls.load()
        if not base.device_id and not os.path.exists(CONFIG_PATH):
            base.device_id = uuid.uuid4().hex
            base.save(CONFIG_PATH)
        s = cls.load(path) if os.path.exists(path) else base
        s.device_id = base.device_id or s.device_id
        s.path = path
        s.save()
        return s

    @classmethod
    def load(cls, path: str = CONFIG_PATH) -> "BotSettings":
        if not os.path.exists(path):
            return cls()
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            known = {k: v for k, v in data.items() if k in cls.__annotations__}
            return cls(**known)
        except Exception:
            return cls()
