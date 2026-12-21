"""게임 창 찾기 / 활성화.

멀티모니터 환경(3840x1080)이라 화면 좌표를 그냥 쓰면 안 된다.
게임 창의 실제 위치를 매번 확인하고, 템플릿 매칭도 클릭도 전부
'게임 창 기준 상대 좌표'로 다루다가 마지막에만 화면 좌표로 바꾼다.
"""

import ctypes
import time
from ctypes import wintypes
from typing import NamedTuple, Optional

GAME_TITLE_HINTS = ("스타 레조넌스", "Star Resonance", "BLUE PROTOCOL")

_user32 = ctypes.windll.user32
_user32.SetProcessDPIAware()


class Rect(NamedTuple):
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def to_screen(self, x: int, y: int) -> tuple:
        """창 기준 좌표 -> 화면 좌표."""
        return self.left + x, self.top + y


class GameWindow(NamedTuple):
    hwnd: int
    title: str
    rect: Rect


def _window_rect(hwnd: int) -> Rect:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def find_game_window(hints=GAME_TITLE_HINTS) -> Optional[GameWindow]:
    found = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not _user32.IsWindowVisible(hwnd):
            return True
        n = _user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if any(h in title for h in hints):
            found.append(GameWindow(hwnd, title, _window_rect(hwnd)))
        return True

    _user32.EnumWindows(EnumWindowsProc(cb), 0)
    if not found:
        return None
    # 가장 큰 창을 고른다 (런처 등 작은 창 제외)
    return max(found, key=lambda w: w.rect.width * w.rect.height)


def window_pid(hwnd: int) -> Optional[int]:
    """창을 소유한 프로세스 id. 클라이언트를 여러 개 띄웠을 때 이 창이 어느
    게임 프로세스인지(= 어느 브리지에 명령을 보내야 하는지) 가리는 데 쓴다."""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value or None


def is_foreground(hwnd: int) -> bool:
    return _user32.GetForegroundWindow() == hwnd


def activate(hwnd: int, wait: float = 0.25) -> bool:
    """게임 창을 앞으로. 이미 활성이면 아무것도 하지 않는다.

    기존 구현이 SwitchToGame을 10초에 한 번으로 제한했던 건, 매번 호출하면
    창 전환이 계속 일어나서였다. 여기서는 '이미 앞이면 건드리지 않는다'로 해결한다.
    """
    if is_foreground(hwnd):
        return True
    _user32.ShowWindow(hwnd, 9)          # SW_RESTORE
    _user32.SetForegroundWindow(hwnd)
    time.sleep(wait)
    return is_foreground(hwnd)
