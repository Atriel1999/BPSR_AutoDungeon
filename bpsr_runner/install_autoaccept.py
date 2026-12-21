"""자동 수락 플러그인(Stellar.AutoAccept)을 이 PC의 게임에 넣는다.

    py -3.11 -m bpsr_runner.install_autoaccept [게임 폴더]     (또는 install_autoaccept.bat)

오토던전과는 별개의 플러그인이다. 봇 프로그램(파이썬)이 필요 없고 DLL 하나로 돈다.
그래서 파이썬이 없는 사람에게는 DLL 만 건네줘도 된다 (make 로 만든 AutoAccept_plugin.zip 의
autoaccept 폴더를 <게임>\\stellar\\plugins\\ 에 넣으면 끝).

    --zip    설치하지 않고, 남에게 줄 AutoAccept_plugin.zip 만 만든다
"""

import filecmp
import os
import shutil
import sys
import zipfile

from .install_plugin import ROOT, REMEMBERED, _choose, find_game_dirs, has_stellar, is_game_dir

SOURCE = os.path.join(ROOT, "stellar_autoaccept", "bin", "Release", "Stellar.AutoAccept.dll")
PLUGIN_SUBDIR = os.path.join("stellar", "plugins", "autoaccept")
ZIP_PATH = os.path.join(ROOT, "AutoAccept_plugin.zip")

README = """자동 수락 (AutoAccept) - Stellar 플러그인
=========================================

파티장이 던전 등에 입장할 때, 또는 매칭이 잡혔을 때 뜨는 확인 창을 대신 눌러줍니다.
극한 공간뿐 아니라 그 확인 창을 쓰는 곳이면 어디서든 동작합니다.
파티장일 때는 누르지 않습니다 (입장을 시작한 사람은 확인할 것이 없습니다).

설치
  1. 게임을 끕니다.
  2. 이 묶음의 autoaccept 폴더를 통째로 아래 위치에 넣습니다:
         <게임 폴더>\\stellar\\plugins\\
     (넣고 나면 <게임 폴더>\\stellar\\plugins\\autoaccept\\Stellar.AutoAccept.dll 이 됩니다)
  3. 게임을 켭니다. Stellar 메뉴에 "자동 수락"(체크표시 아이콘)이 생깁니다.

쓰는 법
  - Stellar 메뉴의 "자동 수락"을 열면 스위치가 있습니다:
        파티 입장 확인 자동 수락      (처음부터 켜져 있음)
        매칭 수락 자동                (처음부터 켜져 있음)
        길드 사냥·월드 보스·불안정 공간에서 자동전투   (처음부터 켜져 있음)
            그 세 곳에 들어가 있는 동안 자동전투를 켜 두고, 나오면 끕니다. 다른 곳에서는 건드리지 않습니다.
        └ 전투가 시작되면 환영 돌진 한 번               (처음에는 꺼져 있음)
            위의 세 곳에 들어갈 때마다 한 번, 환경 공명 스킬 "환영 돌진"을 캐릭터가 보는 쪽으로 씁니다.
            공명 스킬 칸(왼쪽이든 오른쪽이든)에 환영 돌진이 장착되어 있어야 합니다.
            키를 누르는 방식이 아니라서 게임 창이 뒤에 있어도 됩니다.
        초대 자동 수락 - 어떤 초대를
            파티 초대                              (처음부터 켜져 있음)
            상호작용 초대 (같이 하는 동작)          (처음에는 꺼져 있음)
            같이 타기 (2~3인승 탈것) 초대·요청      (처음에는 꺼져 있음)
                누가 내 탈것에 타겠다고 요청할 때와, 다른 사람이 자기 탈것에 타라고 초대할 때 둘 다입니다.
        초대 자동 수락 - 누가 보낸 초대를 받을지 (셋 다 처음에는 꺼져 있음, 하나는 켜야 무엇이든 받습니다)
            친구가 보낸 초대
            길드원이 보낸 초대
            그 밖의 모든 사람
  - 확인 창이나 초대가 뜨고 0.7초쯤 뒤에 수락합니다.
  - 파티 초대는 이미 파티에 들어 있을 때는 받지 않습니다 (지금 파티를 나가게 되기 때문입니다).
  - 길드에 가입하라는 초대는 건드리지 않습니다.

지우기
  - 게임을 끄고 autoaccept 폴더를 지웁니다.

Stellar 2.20.0 기준으로 만들었습니다.
"""


def make_zip() -> int:
    if not os.path.exists(SOURCE):
        print(f"플러그인 파일이 없습니다: {SOURCE}")
        print("  stellar_autoaccept 폴더에서  dotnet build -c Release  를 먼저 실행하세요.")
        return 1
    try:
        with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(SOURCE, os.path.join("autoaccept", "Stellar.AutoAccept.dll"))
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
        print("  (만드는 PC에서는 stellar_autoaccept 폴더에서  dotnet build -c Release)")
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
    target = os.path.join(target_dir, "Stellar.AutoAccept.dll")
    try:
        os.makedirs(target_dir, exist_ok=True)
        if os.path.exists(target) and filecmp.cmp(SOURCE, target, shallow=False):
            print("자동 수락 플러그인: 이미 최신입니다.")
        else:
            shutil.copy2(SOURCE, target)
            print("자동 수락 플러그인: 넣었습니다. 게임을 (다시) 켜면 Stellar 메뉴에 '자동 수락'이 생깁니다.")
    except PermissionError:
        print("자동 수락 플러그인: 파일이 잠겨 있어서 바꿀 수 없습니다 - 게임이 켜져 있습니다.")
        print("  게임을 완전히 끄고 다시 실행하세요.")
        return 2
    except OSError as e:
        print(f"자동 수락 플러그인: 복사하지 못했습니다: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
