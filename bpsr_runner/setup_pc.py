"""새 PC 설치의 뒷부분 (setup.bat 이 파이썬을 마련한 뒤에 부른다).

    1. 봇에 필요한 파이썬 패키지를 깐다 (requirements.txt)
    2. 플러그인을 게임에 넣는다 (install_plugin)

파이썬 자체의 설치는 setup.bat 이 한다 - 파이썬이 없으면 이 파일을 돌릴 수가 없다.
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REQUIREMENTS = os.path.join(ROOT, "requirements.txt")


def install_packages() -> bool:
    """필요한 패키지를 깐다. 이미 다 있으면 아무것도 받지 않는다."""
    from .install_plugin import missing_packages

    missing = missing_packages()
    if not missing:
        print("[2/3] 파이썬 패키지: 이미 다 있습니다.")
        return True
    print("[2/3] 파이썬 패키지를 설치합니다: " + ", ".join(missing))
    print("      (인터넷에서 받습니다. 몇 분 걸릴 수 있습니다)")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
           "-r", REQUIREMENTS]
    try:
        code = subprocess.call(cmd, cwd=ROOT)
    except OSError as e:
        print(f"      pip 을 실행하지 못했습니다: {e}")
        return False
    # 방금 깐 패키지를 이 프로세스가 볼 수 있게 한다.
    import importlib
    importlib.invalidate_caches()
    still = missing_packages()
    if code != 0 or still:
        print("")
        print("      패키지 설치가 끝까지 되지 않았습니다"
              + (f" (아직 없는 것: {', '.join(still)})" if still else "") + ".")
        print("      인터넷 연결을 확인하고 setup.bat 을 다시 실행하세요.")
        return False
    print("      패키지 설치 완료.")
    return True


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if sys.version_info[:2] != (3, 11):
        print(f"주의: 파이썬 {sys.version_info[0]}.{sys.version_info[1]} 입니다 (3.11 기준으로 만들었습니다).")
    print(f"[1/3] 파이썬: {sys.executable}")
    if not install_packages():
        return 4
    print("[3/3] 게임에 플러그인을 넣습니다.")
    from .install_plugin import main as install
    return install(argv)


if __name__ == "__main__":
    sys.exit(main())
