"""Build the two release files.

    dist/AutoDungeon.zip         first install: everything, including the bundled python folder
    dist/AutoDungeon_update.zip  what the in-panel updater applies (no python, no per-PC files)

Usage: python tools/make_release.py <signing key .pem> [python folder to bundle]
The plugin DLL is taken from stellar_bridge/bin/Release (build it first).
The update zip is signed with tools/sign (build it first: dotnet build -c Release in tools/sign);
the bot refuses an update whose .sig does not check out.
"""

import json
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DLL = "stellar_bridge/bin/Release/Stellar.BotBridge.dll"
TOP_FILES = ["setup.bat", "install_plugin.bat", "run_agent.bat", "requirements.txt", "설치방법.txt"]
SKIP_FILES = {"bpsr_runner/settings.json", "bpsr_runner/settings_steam.json", "bpsr_runner/settings_official.json",
              "bpsr_runner/calibration.json"}
SKIP_DIRS = {"__pycache__", "backup", "logs", "screenshots"}


def version(path: str, pattern: str) -> str:
    with open(path, encoding="utf-8") as f:
        m = re.search(pattern, f.read())
    return m.group(1) if m else "0"


def walk(folder: str):
    for base, dirs, files in os.walk(os.path.join(ROOT, folder)):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            if rel in SKIP_FILES or name.endswith((".pyc", ".log", ".old")) or "@" in name:
                continue
            yield full, rel


def main() -> int:
    if len(sys.argv) < 2 or not sys.argv[1].endswith(".pem"):
        print("usage: make_release.py <key.pem> [python folder]")
        return 1
    key = sys.argv[1]
    python_dir = sys.argv[2] if len(sys.argv) > 2 else ""
    ver = version(os.path.join(ROOT, "bpsr_runner", "__init__.py"), r'__version__ = "([^"]+)"')
    plugin = version(os.path.join(ROOT, "stellar_bridge", "Stellar.BotBridge.csproj"), r"<Version>([^<]+)</Version>")
    plugin_py = version(os.path.join(ROOT, "bpsr_runner", "__init__.py"), r'__plugin__ = "([^"]+)"')
    if plugin_py != plugin:
        print(f"bpsr_runner.__plugin__ ({plugin_py}) != csproj Version ({plugin}) - fix one of them")
        return 1
    noted = version(os.path.join(ROOT, "bpsr_runner", "patch_notes.txt"), r"^# (\S+)")
    if noted != ver:
        print(f"patch_notes.txt starts with '{noted}', not {ver} - write the notes of this version first")
        return 1
    if not os.path.exists(os.path.join(ROOT, DLL)):
        print("build the plugin first: dotnet build -c Release in stellar_bridge")
        return 1
    files = []
    # waypoints are not shipped: they live in the waypoint storage (bpsr-routes) and are downloaded there
    for folder in ("bpsr_runner", "pic"):
        files += list(walk(folder))
    files += [(os.path.join(ROOT, n), n) for n in TOP_FILES]
    files.append((os.path.join(ROOT, DLL), DLL))
    manifest = json.dumps({"version": ver, "plugin": plugin}, ensure_ascii=False)

    dist = os.path.join(ROOT, "dist")
    os.makedirs(dist, exist_ok=True)
    upd = os.path.join(dist, "AutoDungeon_update.zip")
    with zipfile.ZipFile(upd, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest)
        for full, rel in files:
            z.write(full, rel)
    print(f"{upd}  ({os.path.getsize(upd) // 1024} KB, v{ver}, plugin {plugin})")
    # small hint for the update button (is a game restart needed?) - the real check is the signed zip
    with open(os.path.join(dist, "AutoDungeon_update.json"), "w", encoding="utf-8") as f:
        f.write(manifest)
    signer = os.path.join(ROOT, "tools", "sign", "bin", "Release", "net8.0", "sign.dll")
    dotnet = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "dotnet", "dotnet.exe")
    r = subprocess.run([dotnet if os.path.exists(dotnet) else "dotnet", signer, upd, ver, key,
                        os.path.join(dist, "AutoDungeon_update.sig")])
    if r.returncode != 0:
        print("signing failed")
        return 2

    # install window (one cmd file with the background picture)
    import make_installer
    print(make_installer.build(dist))

    if python_dir:
        full_zip = os.path.join(dist, "AutoDungeon.zip")
        with zipfile.ZipFile(full_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for full, rel in files:
                z.write(full, "AutoDungeon/" + rel)
            for base, dirs, names in os.walk(python_dir):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for name in names:
                    if name.endswith(".pyc"):
                        continue
                    full = os.path.join(base, name)
                    rel = "python/" + os.path.relpath(full, python_dir).replace(os.sep, "/")
                    z.write(full, "AutoDungeon/" + rel)
        print(f"{full_zip}  ({os.path.getsize(full_zip) // (1024 * 1024)} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
