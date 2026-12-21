"""화면 캡처 + 템플릿 매칭.

좌표는 전부 '게임 창 기준'이다. 화면 절대좌표는 클릭 직전에만 만든다.
템플릿은 1920x1080 기준으로 잘라둔 것이므로 해상도를 바꾸면 다시 떠야 한다.

검색 영역(region)을 지정할 수 있게 해뒀다. 버튼이 항상 같은 자리에 뜨는
UI라면 영역을 좁히는 게 훨씬 빠르고, 무엇보다 엉뚱한 데서 잡히는 오탐이 준다.
"""

import os
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import ImageGrab

from .window import GameWindow, Rect

# 직접 찍어둔 pic/ 을 그대로 쓴다. 한국어 UI 우선, 없으면 영어판으로 폴백.
TEMPLATE_DIRS = ("pic/dungeonkr", "pic/dungeon")


class Match(NamedTuple):
    name: str
    x: int          # 창 기준 중심 좌표
    y: int
    score: float


class Screen:
    def __init__(self, window: GameWindow):
        self.window = window

    def grab(self, region: Optional[Tuple[int, int, int, int]] = None) -> np.ndarray:
        """게임 창(또는 그 안의 region)을 BGR 배열로 캡처. region은 (x, y, w, h)."""
        r: Rect = self.window.rect
        if region is None:
            bbox = (r.left, r.top, r.right, r.bottom)
        else:
            x, y, w, h = region
            bbox = (r.left + x, r.top + y, r.left + x + w, r.top + y + h)
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


class Template(NamedTuple):
    name: str
    filename: str
    threshold: float = 0.85
    region: Optional[Tuple[int, int, int, int]] = None   # 창 기준 (x, y, w, h)
    note: str = ""


class Matcher:
    def __init__(self, screen: Screen, templates: Sequence[Template],
                 template_dirs: Sequence[str] = TEMPLATE_DIRS):
        self.screen = screen
        self.template_dirs = list(template_dirs)
        self.specs: Dict[str, Template] = {t.name: t for t in templates}
        self._cache: Dict[str, np.ndarray] = {}

    # --- 템플릿 로드 --------------------------------------------------------

    def path_of(self, name: str) -> Optional[str]:
        """등록된 디렉터리를 순서대로 뒤져 첫 번째로 존재하는 경로."""
        spec = self.specs.get(name)
        filename = spec.filename if spec else f"{name}.png"
        for d in self.template_dirs:
            path = os.path.join(d, filename)
            if os.path.exists(path):
                return path
        return None

    def exists(self, name: str) -> bool:
        return self.path_of(name) is not None

    def missing(self) -> List[str]:
        return [n for n in self.specs if not self.exists(n)]

    def _image(self, name: str) -> Optional[np.ndarray]:
        if name in self._cache:
            return self._cache[name]
        path = self.path_of(name)
        if path is None:
            return None
        # pic/ 이미지는 RGBA다. 알파를 무시하고 회색조로 읽는다.
        img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return None
        self._cache[name] = img
        return img

    # --- 매칭 --------------------------------------------------------------

    def find(self, name: str, threshold: Optional[float] = None) -> Optional[Match]:
        tpl = self._image(name)
        if tpl is None:
            return None
        spec = self.specs.get(name)
        region = spec.region if spec else None
        thr = threshold if threshold is not None else (spec.threshold if spec else 0.85)

        frame = self.screen.grab(region)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if gray.shape[0] < tpl.shape[0] or gray.shape[1] < tpl.shape[1]:
            return None

        res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val < thr:
            return None

        h, w = tpl.shape
        cx = max_loc[0] + w // 2
        cy = max_loc[1] + h // 2
        if region:
            cx += region[0]
            cy += region[1]
        return Match(name, cx, cy, float(max_val))

    def score(self, name: str) -> float:
        """임계값과 무관하게 최고 점수만 본다. 임계값 튜닝용."""
        m = self.find(name, threshold=0.0)
        return m.score if m else 0.0

    def wait_for(self, name: str, timeout: float = 10.0, interval: float = 0.3,
                 should_stop=lambda: False) -> Optional[Match]:
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            if should_stop():
                return None
            m = self.find(name)
            if m:
                return m
            time.sleep(interval)
        return None

    def find_any(self, names: Sequence[str]) -> Optional[Match]:
        """여러 개 중 먼저 잡히는 것. 실패/확인 팝업처럼 종류가 여럿일 때 쓴다."""
        for n in names:
            m = self.find(n)
            if m:
                return m
        return None

    def gray(self, region: Tuple[int, int, int, int]) -> np.ndarray:
        """영역의 회색조 스냅샷. 전후 비교용."""
        return cv2.cvtColor(self.screen.grab(region), cv2.COLOR_BGR2GRAY)

    @staticmethod
    def diff_pixels(before: np.ndarray, after: np.ndarray,
                    delta: int = 25) -> Tuple[int, float]:
        """두 스냅샷의 (달라진 픽셀 수, 평균 밝기 변화).

        체크 표시처럼 작고 뚜렷한 변화는 평균 밝기로는 거의 안 잡힌다
        (실측 0.7). 달라진 픽셀을 세면 확실하게 갈린다.
        """
        if before.shape != after.shape:
            return 0, 0.0
        d = after.astype(np.int16) - before.astype(np.int16)
        changed = int((np.abs(d) >= delta).sum())
        return changed, float(d.mean())

    def confirm(self, name: str, times: int = 2, interval: float = 0.4) -> Optional[Match]:
        """연속으로 times회 잡혀야 인정한다.

        한 프레임 반짝하고 사라지는 이펙트나, 스킬 이펙트가 겹쳐 잘못 잡히는
        경우를 걸러낸다. 던전 실패 판정처럼 되돌리기 힘든 동작 앞에 쓴다.
        """
        import time
        last = None
        for i in range(times):
            m = self.find(name)
            if not m:
                return None
            last = m
            if i < times - 1:
                time.sleep(interval)
        return last
