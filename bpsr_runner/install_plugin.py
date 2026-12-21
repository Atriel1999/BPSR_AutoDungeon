"""오토던전을 이 PC의 게임에 설치한다.

    py -3.11 -m bpsr_runner.install_plugin [게임 폴더]        (또는 install_plugin.bat)

하는 일:
  1. 게임 폴더를 찾는다
  2. 플러그인 DLL 을 <게임>\\stellar\\plugins\\botbridge\\ 에 넣는다
  3. 그 옆에 agent.json 을 쓴다 - 게임 안의 플러그인이 봇 프로그램(이 폴더의 파이썬
     코드)을 스스로 켤 수 있도록, 파이썬과 이 폴더의 위치를 적어두는 파일이다
  4. 봇에 필요한 파이썬 패키지가 깔려 있는지 본다

게임 폴더는 클라이언트 종류(Steam / 자체 런처)를 가리지 않고 찾는다. 실행 파일 이름이나
설치 위치가 클라이언트마다 달라서, 이름이 아니라 '폴더의 생김새'로 알아본다
(GameAssembly.dll 이 있는 유니티 게임 폴더 + Stellar 가 깔려 있으면 stellar 폴더).
찾는 순서: 직접 준 경로 > 지난번에 쓴 경로 > 지금 켜져 있는 게임 > Steam > 설치 프로그램
목록(레지스트리) > 드라이브를 얕게 훑기.

게임이 켜져 있으면 DLL 이 잠겨 있어서 바꿀 수 없다. 다만 켜져 있을 때 실행하면 게임
폴더를 알아내서 기억해 두므로, 못 찾는 PC에서는 '게임을 켠 채로 한 번, 끄고 한 번'
실행하면 된다.
이 폴더를 다른 곳으로 옮겼으면 다시 한 번 실행해야 한다 (agent.json 의 위치가 달라진다).
"""

import ctypes
import filecmp
import importlib
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "stellar_bridge", "bin", "Release", "Stellar.BotBridge.dll")
LOCAL_PROPS = os.path.join(ROOT, "stellar_bridge", "Local.props")
REMEMBERED = os.path.join(ROOT, "game_dir.txt")
PLUGIN_SUBDIR = os.path.join("stellar", "plugins", "botbridge")

# (import 이름, pip 이름)
PACKAGES = (("requests", "requests"), ("cv2", "opencv-python"), ("numpy", "numpy"),
            ("pynput", "pynput"), ("PIL", "Pillow"))

# 드라이브를 훑을 때 들어가지 않는 폴더 (크고, 게임이 있을 리 없다)
_SKIP_DIRS = {"windows", "$recycle.bin", "system volume information", "programdata",
              "users", "appdata", "node_modules", "winsxs", ".git", "perflogs", "recovery"}


def is_game_dir(path: str) -> bool:
    """이 게임이 깔린 폴더처럼 생겼는가 (클라이언트 종류와 무관하게).

    유니티(IL2CPP) 게임 폴더에는 GameAssembly.dll 이 있다. 거기에 더해 이 게임이라는
    표시가 하나는 있어야 한다: Stellar 가 깔려 있거나(stellar 폴더), 실행 파일/데이터
    폴더 이름이 StarASIA 로 시작하거나.
    """
    if not path or not os.path.isfile(os.path.join(path, "GameAssembly.dll")):
        return False
    if os.path.isdir(os.path.join(path, "stellar")):
        return True
    try:
        names = os.listdir(path)
    except OSError:
        return False
    return any(n.lower().startswith("starasia") for n in names)


def has_stellar(path: str) -> bool:
    return os.path.isdir(os.path.join(path, "stellar"))


def _from_local_props() -> str:
    try:
        with open(LOCAL_PROPS, encoding="utf-8") as f:
            m = re.search(r"<GameInstallDir>(.*?)</GameInstallDir>", f.read(), re.S)
    except OSError:
        return ""
    return m.group(1).strip() if m else ""


def _remembered() -> str:
    try:
        with open(REMEMBERED, encoding="utf-8-sig") as f:
            lines = [x.strip() for x in f if x.strip()]
        return lines[-1] if lines else ""         # 여러 게임이 적혀 있으면 마지막에 넣은 것
    except OSError:
        return ""


def _running_game() -> str:
    """지금 켜져 있는 게임의 폴더. 게임 창 -> 프로세스 -> 실행 파일 위치로 알아낸다."""
    try:
        from .window import find_game_window, window_pid
        win = find_game_window()
        pid = window_pid(win.hwnd) if win is not None else None
        if not pid:
            return ""
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))    # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return os.path.dirname(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def _steam_libraries() -> list:
    """Steam 라이브러리 폴더들. Steam 이 없거나 못 읽으면 빈 목록."""
    roots = []
    try:
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for name in ("SteamPath", "InstallPath"):
                        try:
                            roots.append(winreg.QueryValueEx(k, name)[0])
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    roots += [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]

    libs = []
    for root in roots:
        root = os.path.normpath(root)
        if os.path.isdir(root):
            libs.append(root)
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8") as f:
                for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                    lib = os.path.normpath(m.group(1).replace("\\\\", "\\"))
                    if os.path.isdir(lib):
                        libs.append(lib)
        except OSError:
            pass
    return libs


def _in_steam() -> list:
    found = []
    for lib in _steam_libraries():
        common = os.path.join(lib, "steamapps", "common")
        try:
            names = os.listdir(common)
        except OSError:
            continue
        found += [os.path.join(common, n) for n in names]
    return found


def _in_registry() -> list:
    """설치 프로그램 목록(프로그램 추가/제거)에 적힌 설치 위치들. 자체 런처로 깐 게임이 여기 있다."""
    found = []
    try:
        import winreg
    except ImportError:
        return found
    keys = ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"))
    for hive, path in keys:
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with root:
            for i in range(4096):
                try:
                    name = winreg.EnumKey(root, i)
                except OSError:
                    break
                try:
                    with winreg.OpenKey(root, name) as k:
                        location = winreg.QueryValueEx(k, "InstallLocation")[0]
                except OSError:
                    continue
                if not location:
                    continue
                location = os.path.normpath(str(location).strip('"'))
                # 런처가 적어둔 위치의 바로 아래(또는 그 아래)에 게임이 있는 경우가 많다.
                found.append(location)
                try:
                    for sub in os.listdir(location):
                        p = os.path.join(location, sub)
                        if os.path.isdir(p):
                            found.append(p)
                except OSError:
                    pass
    return found


def _scan_drives(max_depth: int = 6) -> list:
    """고정 드라이브를 얕게 훑어서 게임 폴더처럼 생긴 곳을 찾는다 (마지막 수단)."""
    found = []
    drives = []
    try:
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:     # DRIVE_FIXED
                    drives.append(root)
    except Exception:
        drives = ["C:\\"]

    def walk(folder: str, depth: int) -> None:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        names = {e.name.lower() for e in entries}
        if "gameassembly.dll" in names:
            if is_game_dir(folder):
                found.append(folder)
            return                          # 게임 폴더 안으로는 더 들어가지 않는다
        if depth >= max_depth:
            return
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False) and e.name.lower() not in _SKIP_DIRS \
                        and not e.name.startswith("."):
                    walk(e.path, depth + 1)
            except OSError:
                pass

    for drive in drives:
        walk(drive, 0)
    return found


def _unique_games(paths) -> list:
    out = []
    for p in paths:
        if not p:
            continue
        p = os.path.normpath(p)
        if is_game_dir(p) and not any(os.path.normcase(p) == os.path.normcase(x) for x in out):
            out.append(p)
    return out


def find_game_dirs(given: str = "", deep: bool = True) -> list:
    """게임 폴더 후보들 (믿을 만한 순서). Stellar 가 깔린 곳이 앞에 온다."""
    quick = _unique_games([given, _remembered(), _running_game(), _from_local_props()])
    if quick:
        return quick[:1]                    # 직접 줬거나, 기억해 뒀거나, 지금 켜져 있는 그 게임
    found = _unique_games(_in_steam() + _in_registry())
    if not found and deep:
        print("게임 폴더를 찾는 중입니다 (드라이브를 훑습니다. 잠시 걸릴 수 있습니다)...")
        found = _unique_games(_scan_drives())
    return sorted(found, key=lambda p: not has_stellar(p))


def missing_packages() -> list:
    missing = []
    for module, pip_name in PACKAGES:
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(pip_name)
    return missing


def _choose(candidates: list) -> str:
    """후보가 여럿이면 고르게 한다 (Steam 과 자체 클라이언트를 둘 다 깐 PC)."""
    if len(candidates) == 1:
        return candidates[0]
    print("게임이 여러 곳에 깔려 있습니다. 오토던전을 넣을 곳을 고르세요:")
    for i, p in enumerate(candidates, start=1):
        print(f"  {i}. {p}" + ("" if has_stellar(p) else "   (Stellar 없음)"))
    try:
        answer = input(f"번호 (1-{len(candidates)}, 그냥 Enter 는 1): ").strip()
    except EOFError:
        answer = ""
    try:
        return candidates[max(1, min(len(candidates), int(answer))) - 1]
    except ValueError:
        return candidates[0]


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    given = argv[0].strip('"') if argv else ""

    if not os.path.exists(SOURCE):
        print(f"플러그인 파일이 없습니다: {SOURCE}")
        print("  (만드는 PC에서는 stellar_bridge 폴더에서  dotnet build -c Release)")
        return 1

    if given and not is_game_dir(given):
        print(f"이 폴더는 게임 폴더로 보이지 않습니다: {given}")
        print("  게임 실행 파일과 GameAssembly.dll 이 들어 있는 폴더를 적어주세요.")
        return 1

    candidates = find_game_dirs(given)
    if not candidates:
        print("게임 폴더를 찾지 못했습니다. 둘 중 하나로 하세요:")
        print("  1) 게임을 켠 상태에서 이 파일을 한 번 실행한다 (폴더를 알아내서 기억해 둔다).")
        print("     그다음 게임을 끄고 다시 실행한다.")
        print("  2) 게임이 깔린 폴더를 뒤에 적어서 실행한다. 예:")
        print(r'       install_plugin.bat "D:\Games\StarResonance"')
        return 1
    game = _choose(candidates)
    print(f"게임 폴더: {game}")
    try:
        # 게임마다 한 줄. 이미 적힌 다른 게임은 지우지 않는다 (Steam판·공식판이 같이 쓴다).
        try:
            with open(REMEMBERED, encoding="utf-8-sig") as f:
                known = [x.strip() for x in f if x.strip()]
        except OSError:
            known = []
        known = [x for x in known if os.path.normcase(x) != os.path.normcase(game)] + [game]
        with open(REMEMBERED, "w", encoding="utf-8") as f:
            f.write("\n".join(known) + "\n")
    except OSError:
        pass

    if not has_stellar(game):
        print("이 게임에 Stellar 가 설치되어 있지 않습니다 (stellar 폴더가 없습니다).")
        print("  오토던전은 Stellar 위에서 도는 플러그인입니다. 이 클라이언트에 Stellar 를 먼저")
        print("  설치하고, 게임을 한 번 켰다 끈 뒤 다시 실행하세요.")
        return 1

    target_dir = os.path.join(game, PLUGIN_SUBDIR)
    target = os.path.join(target_dir, "Stellar.BotBridge.dll")
    result = 0
    try:
        os.makedirs(target_dir, exist_ok=True)
        if os.path.exists(target) and filecmp.cmp(SOURCE, target, shallow=False):
            print("플러그인: 이미 최신입니다.")
        else:
            shutil.copy2(SOURCE, target)
            print("플러그인: 넣었습니다. 게임을 켜면 새 버전이 올라옵니다.")
    except PermissionError:
        print("플러그인: 파일이 잠겨 있어서 바꿀 수 없습니다 - 게임이 켜져 있습니다.")
        print("  게임을 완전히 끄고 이 파일을 다시 실행하세요. (게임 폴더는 기억해 뒀습니다)")
        result = 2
    except OSError as e:
        print(f"플러그인: 복사하지 못했습니다: {e}")
        print("  폴더에 쓸 권한이 없으면 이 파일을 '관리자 권한으로 실행' 해보세요.")
        return 1

    # 게임이 켜져 있어도 이 파일은 쓸 수 있다 (플러그인은 봇을 켤 때마다 읽는다).
    agent = {"python": sys.executable, "args": "-m bpsr_runner.agent", "cwd": ROOT}
    try:
        with open(os.path.join(target_dir, "agent.json"), "w", encoding="utf-8") as f:
            json.dump(agent, f, indent=2, ensure_ascii=False)
        print(f"봇 프로그램 위치를 적어뒀습니다: {ROOT}")
        print(f"  파이썬: {sys.executable}")
    except OSError as e:
        print(f"봇 프로그램 위치를 적지 못했습니다: {e}")
        result = result or 1

    missing = missing_packages()
    if missing:
        print("")
        print("봇에 필요한 파이썬 패키지가 없습니다: " + ", ".join(missing))
        print("  이 폴더에서 다음을 실행하세요:")
        print("    py -3.11 -m pip install -r requirements.txt")
        result = result or 4
    else:
        print("파이썬 패키지: 다 있습니다.")

    if result == 0:
        print("")
        print("끝났습니다. 게임을 켜고 Stellar 메뉴에서 '오토던전'을 여세요. 봇 프로그램은 알아서 켜집니다.")
    return result


if __name__ == "__main__":
    sys.exit(main())
