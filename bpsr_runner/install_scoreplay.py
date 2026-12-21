"""악보 자동 연주 플러그인(Stellar.ScorePlay)을 이 PC의 게임에 넣는다.

    py -3.11 -m bpsr_runner.install_scoreplay [게임 폴더]     (또는 install_scoreplay.bat)

오토던전, 자동 수락과는 별개의 플러그인이다. 봇 프로그램(파이썬)이 필요 없고 DLL 하나로 돈다.
그래서 파이썬이 없는 사람에게는 DLL 만 건네줘도 된다 (--zip 으로 만든 ScorePlay_plugin.zip 의
scoreplay 폴더를 <게임>\\stellar\\plugins\\ 에 넣으면 끝).

    --zip    설치하지 않고, 남에게 줄 ScorePlay_plugin.zip 만 만든다
"""

import filecmp
import os
import shutil
import sys
import zipfile

from .install_plugin import ROOT, REMEMBERED, _choose, find_game_dirs, has_stellar, is_game_dir

DLL = "Stellar.ScorePlay.dll"
SOURCE = os.path.join(ROOT, "stellar_scoreplay", "bin", "Release", DLL)
PLUGIN_SUBDIR = os.path.join("stellar", "plugins", "scoreplay")
ZIP_PATH = os.path.join(ROOT, "ScorePlay_plugin.zip")

README = """악보 자동 연주 (Score AutoPlay) - Stellar 플러그인
================================================

밴드 취미의 악보 연주(연습곡, 평가곡 등 노트가 떨어지는 화면)를 대신 쳐 줍니다.
게임이 "이 노트는 이때 눌러야 한다"고 정해 둔 바로 그 시각에, 건반을 눌렀을 때와 같은 게임 기능을
불러서 연주합니다. 키보드를 누르는 방식이 아니라서 게임 창이 뒤에 있어도 되고, 화면을 보고 치는
방식이 아니라서 해상도나 화면 효과와도 상관없습니다.

설치
  1. 게임을 끕니다.
  2. 이 묶음의 scoreplay 폴더를 통째로 아래 위치에 넣습니다:
         <게임 폴더>\\stellar\\plugins\\
     (넣고 나면 <게임 폴더>\\stellar\\plugins\\scoreplay\\Stellar.ScorePlay.dll 이 됩니다)
  3. 게임을 켭니다. Stellar 메뉴에 "악보 자동 연주"(음표 아이콘)가 생깁니다.

쓰는 법
  1. 게임에서 평소처럼 악보를 엽니다 (연주 화면이 뜨고 박자를 세기 시작합니다).
  2. Stellar 메뉴의 "악보 자동 연주" 창에서 [시작]을 누릅니다. 그 곡을 끝까지 쳐 줍니다.
       - 곡이 이미 시작된 뒤에 눌러도 그때부터 이어서 칩니다 (지나간 노트는 놓친 것으로 남습니다).
       - 악보를 열기 전에 미리 눌러 두어도 됩니다 ("대기 중"). 다음에 여는 곡을 칩니다.
  3. 곡이 끝나거나 연주 화면을 닫으면 저절로 꺼집니다. 다음 곡은 다시 [시작]을 누릅니다.
     도중에 멈추려면 [중지]를 누릅니다.

지우기
  - 게임을 끄고 scoreplay 폴더를 지웁니다.

Stellar 2.20.0 기준으로 만들었습니다.
"""


def make_zip() -> int:
    if not os.path.exists(SOURCE):
        print(f"플러그인 파일이 없습니다: {SOURCE}")
        print("  stellar_scoreplay 폴더에서  dotnet build -c Release  를 먼저 실행하세요.")
        return 1
    try:
        with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(SOURCE, os.path.join("scoreplay", DLL))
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
        print("  (만드는 PC에서는 stellar_scoreplay 폴더에서  dotnet build -c Release)")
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
            print("악보 자동 연주 플러그인: 이미 최신입니다.")
        else:
            shutil.copy2(SOURCE, target)
            print("악보 자동 연주 플러그인: 넣었습니다. 게임을 (다시) 켜면 Stellar 메뉴에 '악보 자동 연주'가 생깁니다.")
    except PermissionError:
        print("악보 자동 연주 플러그인: 파일이 잠겨 있어서 바꿀 수 없습니다 - 게임이 켜져 있습니다.")
        print("  게임을 완전히 끄고 다시 실행하세요.")
        return 2
    except OSError as e:
        print(f"악보 자동 연주 플러그인: 복사하지 못했습니다: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
