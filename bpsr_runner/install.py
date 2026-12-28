"""오토던전 설치 (setup.bat 이 부른다). 받은 묶음을 풀고 setup.bat 을 실행하면 이것이 돈다.

    python\\python.exe -m bpsr_runner.install [게임 폴더]

하는 일:
  1. 묶음을 공용 폴더(%LOCALAPPDATA%\\BPSR_AutoDungeon)에 깐다. Steam판과 공식판이 같이 쓴다.
  2. 예전 오토던전(0.1.0, 게임의 plugins\\AutoDungeon 등)이 있으면 그 PC의 것을 옮겨 온다:
       - 설정, 화면 보정값, 배운 던전 번호·보스 지점
       - 그 사람이 녹화한 웨이포인트만. 예전 묶음에 들어 있던 것과 저장소에 이미 있는 것은
         옮기지 않는다 (필요하면 웨이포인트 저장소에서 받는다).
         옮긴 녹화에는 "migrated" 를 적어 두고, 처음 게임에 접속했을 때 그 캐릭터 이름을
         녹화자로 적는다 (routes.claim_migrated).
  3. 게임마다 게임 안 플러그인을 넣고 공용 폴더로 연결한다 (install_plugin).
  4. 예전 오토던전 폴더를 지운다. plugins 안에 두면 Stellar 가 그 안의 dll 을 읽어서 오류가 난다.
     지우기 전에 설정과 웨이포인트는 공용 폴더의 old_backup 에 복사해 둔다.
"""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

from . import install_plugin as ip
from . import routes

PACKAGE = ip.ROOT
TARGET = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "BPSR_AutoDungeon")

# 이 PC의 것이라 묶음으로 덮어쓰지 않는 파일
NEVER = {"bpsr_runner/settings.json", "bpsr_runner/settings_steam.json", "bpsr_runner/settings_official.json",
         "bpsr_runner/calibration.json", "game_dir.txt"}
KEEP_IF_PRESENT = {"bpsr_runner/dungeon_ids.json", "bpsr_runner/boss_points.json"}
SKIP_DIRS = {"__pycache__", "logs", ".git", "old_backup"}


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _inside(path: str, folder: str) -> bool:
    p, f = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def running_game_dirs() -> list:
    """켜져 있는 게임 프로그램(StarASIA*)의 폴더들."""
    if os.environ.get("BPSR_INSTALLER_TEST"):
        return []                         # test runs (sandbox folders) while the real game is open
    try:
        # Bytes, not text: tasklist answers in the Windows code page while this python runs in UTF-8 mode, so
        # one running program with a Korean name made the whole answer None. Only ASCII names matter here.
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True,
                             timeout=15, creationflags=0x08000000).stdout.decode("ascii", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    import ctypes
    k32 = ctypes.windll.kernel32
    dirs = []
    for line in out.splitlines():
        cols = [c.strip('"') for c in line.split('","')]
        if len(cols) < 2 or not cols[0].strip('"').lower().startswith("starasia"):
            continue
        h = k32.OpenProcess(0x1000, False, int(cols[1]))    # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            dirs.append("?")              # running, but its folder is unknown
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(len(buf))
            dirs.append(os.path.dirname(buf.value) if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else "?")
        finally:
            k32.CloseHandle(h)
    return dirs


def game_running(games: list) -> list:
    """고른 게임 중 켜져 있는 것. 다른 게임이 켜져 있는 것은 상관없다 (Steam판·공식판 따로)."""
    running = running_game_dirs()
    if "?" in running:
        return list(games)                # can't tell which one: be safe
    return [g for g in games if any(_inside(r, g) for r in running)]


# --- 1. 공용 폴더에 깔기 ---------------------------------------------------------

def copy_package() -> int:
    """묶음을 공용 폴더에 복사한다. 이 PC의 설정, 웨이포인트는 덮어쓰지 않는다."""
    n = 0
    for here, dirs, files in os.walk(PACKAGE):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            src = os.path.join(here, name)
            rel = os.path.relpath(src, PACKAGE).replace("\\", "/")
            dst = os.path.join(TARGET, rel)
            # 웨이포인트는 묶음에서 가져오지 않는다 (예전 폴더 위에 풀었으면 거기 것은 migrate 가 거른다)
            if rel in NEVER or rel.endswith(".pyc") or rel.startswith("waypoints/"):
                continue
            if rel in KEEP_IF_PRESENT and os.path.exists(dst):
                continue
            try:
                st, dt = os.stat(src), os.stat(dst)
                if st.st_size == dt.st_size and int(st.st_mtime) == int(dt.st_mtime):
                    continue
            except OSError:
                pass
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            n += 1
    return n


# --- 2. 예전 오토던전에서 옮기기 ---------------------------------------------------

def old_installs(games: list) -> list:
    """예전 오토던전 폴더들: 게임의 plugins\\AutoDungeon 과 agent.json 이 가리키던 곳."""
    out = []
    for game in games:
        plugins = os.path.join(game, "stellar", "plugins")
        cands = [os.path.join(plugins, "AutoDungeon")]
        try:
            with open(os.path.join(plugins, "botbridge", "agent.json"), encoding="utf-8-sig") as f:
                cands.append(str(json.load(f).get("cwd") or ""))
        except (OSError, ValueError):
            pass
        for c in cands:
            # 새 묶음을 예전 폴더 위에 풀고 실행했어도 그 폴더는 예전 것이다 (옮기고 지운다)
            if (c and os.path.isdir(os.path.join(c, "bpsr_runner")) and not _same(c, TARGET)
                    and not any(_same(c, x) for x in out)):
                out.append(c)
    return out


def _load(path: str):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _known_paths() -> tuple:
    """옮기지 않을 길: 예전 묶음에 들어 있던 것, 저장소에 있는 것. (지문 모음, 저장소에 물었나)"""
    known = set((_load(os.path.join(os.path.dirname(__file__), "old_package_waypoints.json")) or {})
                .get("hashes", []))
    try:
        known |= routes.server_hashes()
        return known, True
    except Exception:
        return known, False


def migrate(old: str, known: set, stamp: str) -> dict:
    """예전 폴더 하나에서 옮긴다. {"settings": bool, "routes": [이름...], "skipped": n}"""
    got = {"settings": False, "routes": [], "skipped": 0}
    # 지우기 전에 이 PC의 것은 전부 백업 (작은 파일만)
    keep = os.path.join(TARGET, "old_backup", stamp + "_" + os.path.basename(os.path.dirname(old.rstrip("\\/"))))
    for rel in ("bpsr_runner/settings.json", "bpsr_runner/calibration.json", "waypoints"):
        src = os.path.join(old, rel)
        dst = os.path.join(keep, rel)
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
        elif os.path.isfile(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)

    for rel in ("bpsr_runner/settings.json", "bpsr_runner/calibration.json"):
        src, dst = os.path.join(old, rel), os.path.join(TARGET, rel)
        if os.path.isfile(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            got["settings"] = True
    for rel in KEEP_IF_PRESENT:
        # 배운 것은 합친다 (공용 폴더에 없는 것만 더함)
        mine, theirs = _load(os.path.join(TARGET, rel)), _load(os.path.join(old, rel))
        if isinstance(mine, dict) and isinstance(theirs, dict):
            add = {k: v for k, v in theirs.items() if k not in mine}
            if add:
                mine.update(add)
                with open(os.path.join(TARGET, rel), "w", encoding="utf-8") as f:
                    json.dump(mine, f, indent=2, ensure_ascii=False, sort_keys=True)

    wdir = os.path.join(TARGET, "waypoints")
    os.makedirs(os.path.join(wdir, "backup"), exist_ok=True)
    have = set()
    for p in _json_files(wdir):
        d = _load(p)
        if isinstance(d, dict):
            have.add(routes.path_hash(d.get("positions") or []))
    for path in _json_files(os.path.join(old, "waypoints")):
        name = os.path.basename(path)
        d = _load(path)
        if not isinstance(d, dict) or len(d.get("positions") or []) < 2 or "@" in name:
            continue
        h = routes.path_hash(d["positions"])
        if h in known or h in have:
            got["skipped"] += 1
            continue
        meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
        meta.update({"local": True, "migrated": True})
        meta.pop("recorder", None)        # 처음 접속한 캐릭터 이름을 적는다
        meta.pop("uploaded_id", None)
        d["metadata"] = meta
        in_backup = os.path.basename(os.path.dirname(path)) == "backup"
        dst = os.path.join(wdir, "backup" if in_backup else "", name)
        if os.path.exists(dst):
            # 같은 이름이 이미 있으면 이전 녹화로 둔다
            dst = os.path.join(wdir, "backup", f"{name[:-5]}.{stamp}.json")
        with open(dst, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2, ensure_ascii=False)
        have.add(h)
        got["routes"].append(name)
    return got


def _json_files(folder: str) -> list:
    out = []
    for sub in ("", "backup"):
        d = os.path.join(folder, sub)
        if os.path.isdir(d):
            out += [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".json")]
    return out


# --- 4. 예전 폴더 지우기 -----------------------------------------------------------

def remove_old(old: str) -> str:
    if _inside(PACKAGE, old):
        # 지금 이 설치 파일이 그 폴더 안에서 돌고 있다: 끝난 뒤에 지운다
        subprocess.Popen(f'cmd /c ping -n 6 127.0.0.1 >nul & rmdir /s /q "{old}"',
                         creationflags=0x08000000 | 0x00000008, close_fds=True)
        return "설치가 끝나면 지웁니다"
    try:
        shutil.rmtree(old)
        return "지웠습니다"
    except OSError as e:
        return f"다 지우지 못했습니다 ({e}). 게임을 끄고 이 폴더를 직접 지워 주세요"


def find_games(given: str = "") -> list:
    """이 PC의 게임 폴더 전부 (Steam판과 공식판을 둘 다 깐 PC도 있다)."""
    cands = [given]
    for f in (os.path.join(TARGET, "game_dir.txt"), os.path.join(PACKAGE, "game_dir.txt")):
        try:
            cands += [x.strip() for x in open(f, encoding="utf-8-sig") if x.strip()]
        except OSError:
            pass
    games = ip._unique_games(cands + [ip._running_game()] + ip._in_steam() + ip._in_registry())
    return games or ip.find_game_dirs(given)


def _child_out() -> dict:
    """하위 프로세스의 출력도 같은 곳(설치 창의 기록 파일)으로."""
    if os.environ.get("BPSR_INSTALL_LOG"):
        sys.stdout.flush()
        return {"stdout": sys.stdout, "stderr": sys.stdout}
    return {}


# --- 순서 --------------------------------------------------------------------------

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    given = argv[0].strip('"') if argv else ""
    log = os.environ.get("BPSR_INSTALL_LOG")
    if log:
        # 설치 창(AutoDungeon_Install.cmd)이 이 파일을 읽어 진행을 보여 준다
        sys.stdout = sys.stderr = open(log, "w", encoding="utf-8", buffering=1)
    try:
        sys.stdout.reconfigure(line_buffering=True)   # 플러그인 설치(다른 프로세스)와 순서가 섞이지 않게
    except (AttributeError, ValueError):
        pass
    print("오토던전 설치")
    print(f"  설치할 곳: {TARGET}")
    if not os.path.isfile(os.path.join(PACKAGE, "python", "python.exe")):
        print("이 묶음에 python 폴더가 없습니다. python 이 들어 있는 묶음(AutoDungeon.zip)을 받아 주세요.")
        return 1

    picked = [a.strip('"').rstrip("\\/") for a in argv if a.strip('" ')]
    if len(picked) > 1 or (picked and os.path.isdir(os.path.join(picked[0], "stellar"))):
        # 설치 창(AutoDungeon_Install.cmd)에서 고른 게임들: 그대로 쓴다
        games = [g for g in picked if ip.is_game_dir(g) and ip.has_stellar(g)]
        for g in picked:
            if g not in games:
                print(f"  건너뜀 (Stellar 가 깔린 게임 폴더가 아님): {g}")
        if not games:
            return 1
    else:
        games = [g for g in find_games(given) if ip.has_stellar(g)]
        if not games:
            print("Stellar 가 깔린 게임 폴더를 찾지 못했습니다.")
            print('  게임 폴더를 뒤에 적어서 실행하세요. 예: setup.bat "D:\\Games\\StarResonance"')
            return 1
        # 예전 오토던전이 있던 게임은 모두, 없으면 하나만 고른다
        used = [g for g in games if os.path.isfile(os.path.join(g, "stellar", "plugins", "botbridge", "agent.json"))
                or os.path.isdir(os.path.join(g, "stellar", "plugins", "AutoDungeon"))]
        games = used or [ip._choose(games)]

    on = game_running(games)
    if on:
        for g in on:
            print(f"게임이 켜져 있습니다: {g}")
        print("이 게임을 완전히 끄고 다시 실행하세요. (다른 게임은 켜져 있어도 됩니다)")
        return 2

    if not _same(PACKAGE, TARGET):
        print(f"[1/4] 공용 폴더에 복사하는 중... (파일이 많아 1~2분 걸릴 수 있습니다)")
        print(f"      {copy_package()}개 복사")
    os.makedirs(os.path.join(TARGET, "waypoints", "backup"), exist_ok=True)   # 묶음에는 웨이포인트가 없다
    olds = old_installs(games)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if olds:
        print("[2/4] 예전 오토던전에서 옮기는 중...")
        known, asked = _known_paths()
        if not asked:
            print("      (저장소에 연결하지 못해 예전 묶음 파일만 걸렀습니다)")
        for old in olds:
            got = migrate(old, known, stamp)
            print(f"      {old}")
            print(f"        설정: {'옮김' if got['settings'] else '그대로 (이미 있음)'}"
                  f" · 내 녹화 {len(got['routes'])}개 옮김 · 기본/저장소 파일 {got['skipped']}개는 안 옮김")
            for name in got["routes"]:
                print(f"          - {name}")
    else:
        print("[2/4] 예전 오토던전 없음")

    try:
        lines = [x.strip() for x in open(os.path.join(TARGET, "game_dir.txt"), encoding="utf-8-sig") if x.strip()]
    except OSError:
        lines = []
    for g in games:
        if not any(_same(g, x) for x in lines):
            lines.append(g)
    with open(os.path.join(TARGET, "game_dir.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    # 묶음이 옛것이어도 설치하는 순간 최신으로 (릴리스에서 받아 서명을 확인한다)
    print("[3/4] 최신 버전 확인 · 게임 안 플러그인 넣는 중...")
    sys.stdout.flush()
    subprocess.run([os.path.join(TARGET, "python", "python.exe"), "-X", "utf8",
                    "-m", "bpsr_runner.updater", "--install-latest"], cwd=TARGET, **_child_out())
    result = 0
    for g in games:
        print(f"      {g}")
        sys.stdout.flush()
        r = subprocess.run([os.path.join(TARGET, "python", "python.exe"), "-X", "utf8",
                            "-m", "bpsr_runner.install_plugin", g], cwd=TARGET, **_child_out())
        result = result or r.returncode

    if olds:
        print("[4/4] 예전 오토던전 폴더 정리")
        for old in olds:
            print(f"      {old}: {remove_old(old)}")
        print(f"      (예전 설정·웨이포인트 사본: {os.path.join(TARGET, 'old_backup')})")
    if result == 0:
        print("")
        print("설치가 끝났습니다. 게임을 켜고 Stellar 메뉴에서 '오토던전'을 여세요.")
        print("웨이포인트는 패널의 [웨이포인트 저장소 열기]에서 받습니다.")
        if (not os.environ.get("BPSR_INSTALL_LOG")      # the install window removes its own temp copy
                and not _same(PACKAGE, TARGET) and not any(_inside(PACKAGE, o) for o in olds)):
            print(f"받은 묶음 폴더({PACKAGE})는 지워도 됩니다.")
    return result


if __name__ == "__main__":
    sys.exit(main())
