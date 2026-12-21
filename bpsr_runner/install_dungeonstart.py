"""던전 원격 시작 플러그인(Stellar.DungeonStart)을 이 PC의 게임에 넣는다.

    py -3.11 -m bpsr_runner.install_dungeonstart [게임 폴더]     (또는 install_dungeonstart.bat)

오토던전, 자동 수락, 악보 자동 연주와는 별개의 플러그인이다. 봇 프로그램(파이썬)이 필요 없고 DLL 하나로 돈다.
그래서 파이썬이 없는 사람에게는 DLL 만 건네줘도 된다 (--zip 으로 만든 DungeonStart_plugin.zip 의
dungeonstart 폴더를 <게임>\\stellar\\plugins\\ 에 넣으면 끝).

    --zip    설치하지 않고, 남에게 줄 DungeonStart_plugin.zip 만 만든다
"""

import filecmp
import os
import shutil
import sys
import zipfile

from .install_plugin import ROOT, REMEMBERED, _choose, find_game_dirs, has_stellar, is_game_dir

DLL = "Stellar.DungeonStart.dll"
SOURCE = os.path.join(ROOT, "stellar_dungeonstart", "bin", "Release", DLL)
PLUGIN_SUBDIR = os.path.join("stellar", "plugins", "dungeonstart")
ZIP_PATH = os.path.join(ROOT, "DungeonStart_plugin.zip")

README = """던전 원격 시작 (Remote Dungeon Start) - Stellar 플러그인
=================================================

불안정 공간 / 극한 공간(마스터 포함) 안에서, 시작 장치까지 걸어가지 않고 던전을 시작하는 버튼입니다.
장치를 열고 확인을 누른 것과 같은 게임 기능을 부릅니다 (열쇠는 쓰지 않습니다). 누르면 평소처럼
카운트다운 뒤에 시작됩니다. 파티장(또는 혼자일 때)만 누를 수 있습니다.

설치
  1. 게임을 끕니다.
  2. 이 묶음의 dungeonstart 폴더를 통째로 아래 위치에 넣습니다:
         <게임 폴더>\\stellar\\plugins\\
     (넣고 나면 <게임 폴더>\\stellar\\plugins\\dungeonstart\\Stellar.DungeonStart.dll 이 됩니다)
  3. 게임을 켭니다. Stellar 메뉴에 "던전 원격 시작"(재생 버튼 아이콘)이 생깁니다.

쓰는 법
  - 던전에 들어간 뒤 Stellar 메뉴의 "던전 원격 시작"을 열고 [던전 시작]을 누릅니다.
  - 시작할 수 없는 곳(마을, 다른 종류의 던전, 이미 시작된 판, 파티원일 때)에서는 버튼이 눌리지 않고
    그 이유가 버튼 아래에 나옵니다.

지우기
  - 게임을 끄고 dungeonstart 폴더를 지웁니다.

Stellar 2.20.0 기준으로 만들었습니다.
"""


def make_zip() -> int:
    if not os.path.exists(SOURCE):
        print(f"플러그인 파일이 없습니다: {SOURCE}")
        print("  stellar_dungeonstart 폴더에서  dotnet build -c Release  를 먼저 실행하세요.")
        return 1
    try:
        with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(SOURCE, os.path.join("dungeonstart", DLL))
            z.writestr("설치방법.txt", README.replace("\n", "\r\n"))
    except PermissionError:
        print(f"묶음 파일이 사용 중이라 다시 만들지 못했습니다: {ZIP_PATH}")
        return 1
    print(f"만들었습니다: {ZIP_PATH}  ({os.path.getsize(ZIP_PATH) // 1024} KB)")
    print("  이 파일 하나만 건네주면 됩니다. 안의 설치방법.txt 를 따라 하면 됩니다.")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--zip" in argv:
        return make_zip()
    given = argv[0].strip('"') if argv else ""

    if not os.path.exists(SOURCE):
        print(f"플러그인 파일이 없습니다: {SOURCE}")
        print("  (만드는 PC에서는 stellar_dungeonstart 폴더에서  dotnet build -c Release)")
        return 1
    if given and not is_game_dir(given):
        print(f"이 폴더는 게임 폴더로 보이지 않습니다: {given}")
        return 1

    candidates = find_game_dirs(given)
    if not candidates:
        print("게임 폴더를 찾지 못했습니다. 게임을 켠 상태에서 한 번 실행하거나,")
        print("게임이 깔린 폴더를 뒤에 적어서 실행하세요.")
        return 1
    game = _choose(candidates)
    print(f"게임 폴더: {game}")
    try:
        with open(REMEMBERED, "w", encoding="utf-8") as f:
            f.write(game)
    except OSError:
        pass
    if not has_stellar(game):
        print("이 게임에 Stellar 가 설치되어 있지 않습니다 (stellar 폴더가 없습니다).")
        return 1

    target_dir = os.path.join(game, PLUGIN_SUBDIR)
    target = os.path.join(target_dir, DLL)
    try:
        os.makedirs(target_dir, exist_ok=True)
        if os.path.exists(target) and filecmp.cmp(SOURCE, target, shallow=False):
            print("던전 원격 시작 플러그인: 이미 최신입니다.")
        else:
            shutil.copy2(SOURCE, target)
            print("던전 원격 시작 플러그인: 넣었습니다. 게임을 (다시) 켜면 Stellar 메뉴에 '던전 원격 시작'이 생깁니다.")
    except PermissionError:
        print("던전 원격 시작 플러그인: 파일이 잠겨 있어서 바꿀 수 없습니다 - 게임이 켜져 있습니다.")
        print("  게임을 완전히 끄고 다시 실행하세요.")
        return 2
    except OSError as e:
        print(f"던전 원격 시작 플러그인: 복사하지 못했습니다: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
