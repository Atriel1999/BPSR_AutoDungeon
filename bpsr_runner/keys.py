"""키 입력.

SendInput에 스캔코드로 직접 쏜다. 게임은 보통 DirectInput 경로로 키를 읽는데,
그쪽은 가상키(VK) 이벤트를 무시하고 스캔코드만 본다. pynput은 기본이 VK라서
게임에 따라 입력이 통째로 씹힌다. (기존 launcher.py가 pynput과 keyboard를
동시에 눌러댔던 것도 이 문제를 우회하려던 흔적으로 보인다.)

이 모듈의 계약: 어떤 경로로 함수를 빠져나가도 누른 키는 반드시 뗀다.
봇이 죽었는데 W가 눌린 채로 남는 상황이 제일 위험하다.
"""

import atexit
import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes
from typing import Iterable, Set

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

# 키 이름 -> 스캔코드 (Set 1)
SCANCODES = {
    "w": 0x11, "a": 0x1E, "s": 0x1F, "d": 0x20,
    "e": 0x12, "f": 0x21, "h": 0x23, "r": 0x13, "q": 0x10,
    "b": 0x30, "i": 0x17, "p": 0x19, "n": 0x31, "m": 0x32,
    "space": 0x39, "esc": 0x01, "tab": 0x0F, "shift": 0x2A, "ctrl": 0x1D,
    "`": 0x29, "~": 0x29,
    "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06,
}


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)


def _send(scan: int, keyup: bool) -> None:
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if keyup else 0)
    inp = _INPUT(type=INPUT_KEYBOARD,
                 u=_INPUTUNION(ki=_KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags,
                                              time=0, dwExtraInfo=0)))
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


class Keyboard:
    """눌린 키를 추적해서 반드시 떼주는 키보드."""

    def __init__(self):
        self._held: Set[str] = set()
        # 키를 누르기 직전에 부를 함수 (없으면 None). 봇은 여기에 '게임 창을 앞으로'를
        # 건다. 키 입력은 앞에 있는 창으로 가기 때문에, 키를 쓸 때는 게임이 앞에
        # 있어야 한다 - 반대로 키를 안 쓰는 동안에는 창을 건드릴 이유가 없다.
        # 그래서 '지금부터 키를 쓸지도 모르니 미리 앞으로'가 아니라 '누르는 그 순간에'
        # 한다. 떼는 쪽(release)에는 걸지 않는다. 대신 남의 창에 keyup 이 가면 해가 될 수
        # 있어서(유튜브는 스페이스 keyup 에 멈춘다) 누르지 않은 키는 떼지 않는다 (release_all).
        self.before_press = None
        atexit.register(self.release_all)

    @staticmethod
    def _scan(key: str) -> int:
        code = SCANCODES.get(key.lower())
        if code is None:
            raise KeyError(f"스캔코드가 등록되지 않은 키입니다: {key!r}")
        return code

    def press(self, key: str) -> None:
        scan = self._scan(key)              # 모르는 키면 창을 건드리기 전에 실패한다
        if self.before_press is not None:
            self.before_press()
        _send(scan, keyup=False)
        self._held.add(key.lower())

    def release(self, key: str) -> None:
        _send(self._scan(key), keyup=True)
        self._held.discard(key.lower())

    def release_all(self) -> None:
        """이 키보드가 눌러 놓고 아직 안 뗀 키만 뗀다.

        예전에는 눌린 기록이 없어도 WASD·스페이스·시프트를 무조건 뗐다. 그런데 keyup 은
        그때 앞에 있는 창으로 가고, 브라우저의 유튜브는 스페이스를 '뗄 때' 재생/일시정지를
        바꾼다. 봇은 전투 시작·지점 액션마다 이걸 불러서, 게임을 뒤에 두고 유튜브를 보면
        20초쯤마다 영상이 멈췄다 섰다 했다 (2026-11-22 실측: 멈춘 순간과 keyup 이 같은 0.1초).
        누른 키는 press() 가 _held 에 적으므로 기록만 떼면 된다.
        """
        for key in list(self._held):
            try:
                _send(self._scan(key), keyup=True)
            except KeyError:
                pass
        self._held.clear()

    def tap(self, key: str, duration: float = 0.05) -> None:
        self.press(key)
        try:
            time.sleep(duration)
        finally:
            self.release(key)

    @contextmanager
    def hold(self, keys: Iterable[str]):
        """with 블록 동안 키를 누르고 있는다. 예외가 나도 뗀다."""
        keys = list(keys)
        try:
            for k in keys:
                self.press(k)
            yield
        finally:
            for k in keys:
                try:
                    self.release(k)
                except Exception:
                    pass

    def hold_for(self, keys: Iterable[str], duration: float) -> None:
        with self.hold(keys):
            time.sleep(duration)

    @property
    def held(self) -> Set[str]:
        return set(self._held)
