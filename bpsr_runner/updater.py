"""프로그램 자동 업데이트 (GitHub 릴리스).

릴리스에 AutoDungeon_update.zip 과 그 서명 AutoDungeon_update.sig 가 붙어 있다.
서명이 없거나 맞지 않으면 아무것도 바꾸지 않는다 (signature.py, 종합툴 core.sig 와 같은 열쇠). 안에는 manifest.json 과 바꿀 파일들이 있다:

    manifest.json   {"version": "0.2.0", "plugin": "0.6.0"}
    bpsr_runner/ ... pic/ ... waypoints/ ... *.bat ... stellar_bridge/bin/Release/Stellar.BotBridge.dll

받는 쪽 규칙:
  - settings.json, calibration.json (이 PC의 설정)은 zip 에 없고, 있어도 쓰지 않는다.
  - dungeon_ids.json, boss_points.json (돌면서 배운 것)과 waypoints 의 파일은 이 PC에 없을 때만 넣는다.
    새 던전 경로는 들어오고, 내가 녹화한 것은 덮이지 않는다.
  - 게임 안 플러그인 DLL 은 게임 폴더마다 그 안의 파일 버전을 보고, manifest 의 plugin 보다 낮은 것만 바꾼다
    (Steam판과 공식판이 프로그램 하나를 같이 쓴다. 한쪽에서 업데이트해도 양쪽 DLL 이 바뀌어야 한다).
    게임이 켜져 있어 잠겨 있으면 옛 파일 이름을 바꿔 두고 새 파일을 넣는다 (게임을 다시 켜면 적용).
  - 다 넣으면 봇 프로그램을 다시 켠다 (게임은 그대로).
"""

import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from typing import Optional, Tuple

import requests

REPO = "Atriel1999/BPSR_AutoDungeon"
ASSET = "AutoDungeon_update.zip"
SIG_ASSET = "AutoDungeon_update.sig"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIMEOUT = 20

NEVER = {"bpsr_runner/settings.json", "bpsr_runner/settings_steam.json", "bpsr_runner/settings_official.json",
         "bpsr_runner/calibration.json", "game_dir.txt"}
KEEP_IF_PRESENT = {"bpsr_runner/dungeon_ids.json", "bpsr_runner/boss_points.json"}
DLL = "stellar_bridge/bin/Release/Stellar.BotBridge.dll"


def _ver(text: str) -> tuple:
    out = []
    for part in str(text).lstrip("vV").split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def newer(a: str, b: str) -> bool:
    """a 가 b 보다 높은 버전인가."""
    return _ver(a) > _ver(b)


INFO_ASSET = "AutoDungeon_update.json"   # {"version", "plugin"} - 받기 전에 게임 재시작이 필요한지 보여주려고


def check() -> Optional[Tuple[str, str, str]]:
    """(새 버전, zip 주소, 함께 오는 플러그인 버전 - 모르면 ""). 새 버전이 없거나 서명 파일이 없으면 None.
    연결이 안 되면 예외."""
    from . import __version__
    r = requests.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=TIMEOUT,
                     headers={"Accept": "application/vnd.github+json"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    tag = str(data.get("tag_name", "")).lstrip("vV")
    if not tag or not newer(tag, __version__):
        return None
    names = {a.get("name"): str(a.get("browser_download_url")) for a in data.get("assets", [])}
    if ASSET in names and SIG_ASSET in names:
        plugin = ""
        if INFO_ASSET in names:
            try:
                plugin = str(requests.get(names[INFO_ASSET], timeout=TIMEOUT).json().get("plugin", ""))
            except Exception:
                plugin = ""
        return tag, names[ASSET], plugin
    return None


def _game_plugin_dirs() -> list:
    """오토던전을 쓰는 게임마다의 플러그인 폴더. game_dir.txt 에 게임 폴더가 한 줄에 하나씩 있다
    (오토던전 하나를 Steam판과 공식판이 같이 쓸 수 있다)."""
    try:
        with open(os.path.join(ROOT, "game_dir.txt"), encoding="utf-8-sig") as f:
            games = [line.strip() for line in f if line.strip()]
    except OSError:
        return []
    out = []
    for game in games:
        path = os.path.join(game, "stellar", "plugins", "botbridge")
        if os.path.isdir(path):
            out.append(path)
    return out


def dll_version(path: str) -> str:
    """File version of a DLL ("0.8.2.0"), "0" when missing or unreadable."""
    import ctypes
    api = ctypes.windll.version
    size = api.GetFileVersionInfoSizeW(path, None)
    if not size:
        return "0"
    buf = ctypes.create_string_buffer(size)
    ptr, length = ctypes.c_void_p(), ctypes.c_uint()
    if (not api.GetFileVersionInfoW(path, 0, size, buf)
            or not api.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)) or length.value < 16):
        return "0"
    info = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))     # VS_FIXEDFILEINFO
    return f"{info[2] >> 16}.{info[2] & 0xffff}.{info[3] >> 16}.{info[3] & 0xffff}"


def _put_dll(data: bytes, plugin: str) -> str:
    """Put the plugin into every game folder whose file is older. One line for the user, "" if none was."""
    dirs = _game_plugin_dirs()
    if not dirs:
        return " (게임 폴더를 몰라 플러그인은 못 바꿨습니다 - install_plugin.bat 을 실행하세요)"
    old = [d for d in dirs if newer(plugin, dll_version(os.path.join(d, "Stellar.BotBridge.dll")))]
    return "".join(sorted({_put_dll_one(d, data) for d in old}))


def sync_plugins(plugin: str) -> str:
    """Bring game folders with an older plugin up to the copy that came with this program. Needed when the
    program was updated from the other game (Steam / official): this game's DLL was not replaced then, and
    restarting the game alone could never fix it."""
    source = os.path.join(ROOT, *DLL.split("/"))
    if newer(plugin, dll_version(source)):
        return ""                       # our own copy is not the new one either
    with open(source, "rb") as f:
        data = f.read()
    return _put_dll(data, plugin)


def _put_dll_one(target_dir: str, data: bytes) -> str:
    target = os.path.join(target_dir, "Stellar.BotBridge.dll")
    tmp = target + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        os.replace(tmp, target)
        return " · 게임 안 플러그인도 바꿨습니다 (게임을 다시 켜면 적용)"
    except PermissionError:
        pass
    # 게임이 쥐고 있는 파일은 지우거나 덮을 수 없지만 이름은 바꿀 수 있다.
    old = target + ".old"
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        old = target + f".old{os.getpid()}"
    try:
        os.replace(target, old)
        os.replace(tmp, target)
        return " · 게임 안 플러그인도 바꿨습니다 (게임을 다시 켜면 적용)"
    except OSError as e:
        return f" (플러그인은 못 바꿨습니다: {e} - 게임을 끄고 install_plugin.bat 을 실행하세요)"


def apply(url: str) -> str:
    """zip 을 받아 넣는다. 사용자에게 보여줄 한 줄을 돌려준다. 실패하면 예외."""
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    s = requests.get(url.rsplit("/", 1)[0] + "/" + SIG_ASSET, timeout=TIMEOUT)
    s.raise_for_status()
    from . import signature
    ok, signed_version, why = signature.check(r.content, s.text)
    if not ok:
        raise ValueError(f"서명 확인 실패 - {why}. 업데이트하지 않았습니다")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    if "manifest.json" not in names or "bpsr_runner/__init__.py" not in names:
        raise ValueError("업데이트 파일이 올바르지 않습니다")
    manifest = json.loads(z.read("manifest.json").decode("utf-8"))
    if str(manifest.get("version")) != signed_version:
        raise ValueError("서명의 버전과 파일의 버전이 다릅니다. 업데이트하지 않았습니다")
    root = os.path.realpath(ROOT)
    added = 0
    for name in sorted(names):
        if name.endswith("/") or name == "manifest.json" or name in NEVER:
            continue
        dest = os.path.realpath(os.path.join(ROOT, name))
        if not dest.startswith(root + os.sep):
            continue                    # 폴더 밖으로 나가는 이름은 무시
        keep = name in KEEP_IF_PRESENT or (name.startswith("waypoints/") and name.count("/") == 1)
        if keep and os.path.exists(dest):
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = dest + ".upd"
        with open(tmp, "wb") as f:
            f.write(z.read(name))
        os.replace(tmp, dest)
        if name.startswith("waypoints/"):
            added += 1
    note = f"v{manifest.get('version', '?')} 로 업데이트했습니다"
    if added:
        note += f" · 새 경로 {added}개"
    if DLL in names:
        note += _put_dll(z.read(DLL), str(manifest.get("plugin", "0")))
    shutil.rmtree(os.path.join(ROOT, "bpsr_runner", "__pycache__"), ignore_errors=True)
    return note


def relaunch(port: Optional[int], parent: Optional[int]) -> None:
    """봇 프로그램을 새로 켠다. 부른 쪽은 곧바로 끝나야 한다 (한 게임에 하나만 붙는다)."""
    args = [sys.executable, "-m", "bpsr_runner.agent"]
    if port:
        args += ["--port", str(port)]
    if parent:
        args += ["--parent", str(parent)]
    subprocess.Popen(args, cwd=ROOT, creationflags=0x08000000 | 0x00000200,   # 창 없이, 따로
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True)


def install_latest() -> int:
    """설치할 때 쓴다 (install.py 가 공용 폴더의 파이썬으로 부른다): 릴리스에 더 새 버전이 있으면
    받아서 서명을 확인하고 이 폴더에 넣는다. 0 = 최신으로 했다/이미 최신, 1 = 못 받았다 (묶음 버전 그대로)."""
    from . import __version__
    try:
        found = check()
    except Exception as e:
        print(f"      최신 버전을 확인하지 못했습니다 ({e}). 묶음의 v{__version__} 으로 깝니다.")
        return 1
    if not found:
        print(f"      v{__version__} 이 최신입니다.")
        return 0
    version, url = found[0], found[1]
    print(f"      새 버전 v{version} 을 받는 중...")
    try:
        # 설치 중에는 게임이 꺼져 있다: 플러그인도 바로 바꾼다
        print("      " + apply(url))
        return 0
    except Exception as e:
        print(f"      받지 못했습니다 ({e}). 묶음의 v{__version__} 으로 깝니다.")
        return 1


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--install-latest"]:
        sys.exit(install_latest())
