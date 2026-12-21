"""다른 PC로 옮길 묶음(zip)을 만든다.

    py -3.11 -m bpsr_runner.make_package        (또는 make_package.bat)

프로젝트 폴더에서 봇을 돌리는 데 필요한 것만 골라 AutoDungeon_package.zip 으로 묶는다.
받는 PC에서는 아무 데나 풀고 install_plugin.bat 을 실행하면 된다 (설치방법.txt).

넣는 것:  봇 코드(bpsr_runner), 웨이포인트, 화면 인식용 그림(pic), 빌드된 플러그인 DLL,
          실행 파일(.bat), requirements.txt, 설치방법.txt,
          python 폴더 - 설치가 필요 없는 파이썬 3.11(python.org 의 임베드용)에 봇이 쓰는 패키지를
          미리 깔아 둔 것. 이게 있으면 받는 PC에 파이썬을 설치할 필요가 없다 (.bat 들이 이걸 먼저 쓴다).
빼는 것:  이 PC에만 해당하는 것(게임 폴더 위치, 방향 보정값), 기록/백업/캐시,
          플러그인 소스, 패킷 프로그램(StarResonanceAPIV5.exe - 이제 필요 없다)
"""

import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT = os.path.join(ROOT, "AutoDungeon_package.zip")
TOP = "AutoDungeon"            # zip 안의 최상위 폴더 이름

DLL = os.path.join("stellar_bridge", "bin", "Release", "Stellar.BotBridge.dll")
ROOT_FILES = ("setup.bat", "install_plugin.bat", "run_agent.bat", "requirements.txt",
              "설치방법.txt")
# 이 PC에만 맞는 값들. 받는 쪽에서 새로 만들어진다.
SKIP_FILES = {os.path.join("bpsr_runner", "calibration.json")}
SKIP_DIRS = {"__pycache__", "backup", "logs", "screenshots"}
BUNDLED_PYTHON = os.path.join("python", "python.exe")


def collect() -> list:
    files = []
    for folder in ("bpsr_runner", "waypoints", "pic", "python"):
        for base, dirs, names in os.walk(os.path.join(ROOT, folder)):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in names:
                rel = os.path.relpath(os.path.join(base, name), ROOT)
                if rel in SKIP_FILES or name.endswith((".pyc", ".log", ".old")):
                    continue
                files.append(rel)
    for rel in (DLL,) + ROOT_FILES:
        if os.path.exists(os.path.join(ROOT, rel)):
            files.append(rel)
    return sorted(files)


def main() -> int:
    if not os.path.exists(os.path.join(ROOT, DLL)):
        print(f"플러그인 DLL 이 없습니다: {DLL}")
        print("  stellar_bridge 폴더에서  dotnet build -c Release  를 먼저 실행하세요.")
        return 1
    files = collect()
    if BUNDLED_PYTHON not in files:
        print("주의: python 폴더(설치가 필요 없는 파이썬)가 없습니다. 받는 PC에서 setup.bat 으로 파이썬을 깔아야 합니다.")
    missing = [f for f in ROOT_FILES if f not in files]
    if missing:
        print("경고: 이 파일들이 없어서 빠졌습니다: " + ", ".join(missing))
    output = OUTPUT
    try:
        z = zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED)
    except PermissionError:
        # 예전 묶음이 열려 있다 (탐색기에서 열어뒀거나 복사 중). 덮어쓰지 못하니 다른 이름으로 만든다.
        output = os.path.join(ROOT, time.strftime("AutoDungeon_package_%H%M%S.zip"))
        print(f"예전 묶음 파일이 사용 중이라 덮어쓰지 못했습니다. 새 이름으로 만듭니다.")
        z = zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED)
    with z:
        for rel in files:
            z.write(os.path.join(ROOT, rel), os.path.join(TOP, rel))
    size = os.path.getsize(output) / (1024 * 1024)
    routes = sum(1 for f in files if f.startswith("waypoints"))
    print(f"만들었습니다: {output}")
    print(f"  파일 {len(files)}개, {size:.1f} MB (웨이포인트 {routes}개 포함)")
    if BUNDLED_PYTHON in files:
        print("  파이썬이 들어 있습니다 - 받는 PC에 파이썬을 설치할 필요가 없습니다.")
    print("  이 파일을 다른 PC로 옮겨서 풀고, 그 안의 '설치방법.txt' 를 따라 하세요.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
