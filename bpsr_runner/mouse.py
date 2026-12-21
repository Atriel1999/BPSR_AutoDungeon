"""마우스 입력 (SendInput 절대좌표).

멀티모니터라 MOUSEEVENTF_VIRTUALDESK를 써서 가상 데스크톱 전체 기준으로
0~65535 정규화한다. 이걸 빼먹으면 두 번째 모니터가 있을 때 좌표가 어긋난다.
"""

import ctypes
import time
from ctypes import wintypes

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

_user32 = ctypes.windll.user32
_user32.SetProcessDPIAware()


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _virtual_desktop() -> tuple:
    return (_user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
            _user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
            _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


def _send_mouse(flags: int, dx: int = 0, dy: int = 0) -> None:
    inp = _INPUT(type=INPUT_MOUSE,
                 u=_INPUTUNION(mi=_MOUSEINPUT(dx=dx, dy=dy, mouseData=0,
                                              dwFlags=flags, time=0, dwExtraInfo=0)))
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def move_to(x: int, y: int) -> None:
    """화면 절대좌표로 커서 이동."""
    vx, vy, vw, vh = _virtual_desktop()
    nx = int((x - vx) * 65535 / max(vw - 1, 1))
    ny = int((y - vy) * 65535 / max(vh - 1, 1))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def click(x: int, y: int, settle: float = 0.06, hold: float = 0.05) -> None:
    """이동 -> 잠깐 대기 -> 클릭.

    게임 UI는 호버 상태가 잡혀야 클릭을 먹는 경우가 있어서 이동 후 한 박자 쉰다.
    """
    move_to(x, y)
    time.sleep(settle)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(hold)
    _send_mouse(MOUSEEVENTF_LEFTUP)


def drag(x1: int, y1: int, x2: int, y2: int,
         steps: int = 24, hold: float = 0.12, settle: float = 0.25) -> None:
    """(x1,y1)에서 (x2,y2)로 왼쪽 버튼을 누른 채 끈다. 좌표는 화면 절대좌표.

    한 번에 목적지로 순간이동시키면 게임 UI가 드래그로 인식하지 못한다
    (마우스가 '움직였다'는 이벤트가 한 번뿐이라 관성 스크롤이 안 걸린다).
    그래서 여러 스텝으로 나눠 조금씩 옮긴다.

    누르기 전후로 한 박자씩 쉬는 이유도 같다. 누르자마자 움직이면 UI가
    아직 그랩 상태로 넘어가기 전이라 첫 몇 스텝이 통째로 버려진다.
    """
    move_to(x1, y1)
    time.sleep(settle)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(hold)

    steps = max(1, steps)
    for i in range(1, steps + 1):
        t = i / steps
        move_to(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
        time.sleep(0.012)

    time.sleep(hold)
    _send_mouse(MOUSEEVENTF_LEFTUP)
    time.sleep(settle)


def position() -> tuple:
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y
