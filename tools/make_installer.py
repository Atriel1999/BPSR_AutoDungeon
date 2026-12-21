"""Build dist/AutoDungeon_Install.cmd: installer/AutoDungeon_Install.cmd with the background picture
(installer/background.jpg) put in as base64. CRLF, no BOM (cmd reads the first line)."""
import base64
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build(out_dir: str = "") -> str:
    src = open(os.path.join(ROOT, "installer", "AutoDungeon_Install.cmd"), encoding="utf-8").read()
    pic = base64.b64encode(open(os.path.join(ROOT, "installer", "background.jpg"), "rb").read()).decode("ascii")
    assert src.count("__BACKGROUND__") == 2   # the placeholder line and the comment that names it
    src = src.replace("$BgB64 = '__BACKGROUND__'", f"$BgB64 = '{pic}'")
    out_dir = out_dir or os.path.join(ROOT, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "AutoDungeon_Install.cmd")
    with open(out, "w", encoding="utf-8", newline="\r\n") as f:
        f.write(src.replace("\r\n", "\n"))
    return out


if __name__ == "__main__":
    print(build(sys.argv[1] if len(sys.argv) > 1 else ""))
