"""창 없는 봇 프로그램. 화면은 게임 안의 오토던전 패널이 맡는다.

    py -3.11 -m bpsr_runner.agent          (또는 run_agent.bat)

보통은 직접 켤 일이 없다. 게임 안의 플러그인이 켠다 (--port, --parent 를 붙여서,
창 없이). 그렇게 켜졌을 때는 게임이 꺼지면 같이 꺼지고, 로그는 logs/agent_<포트>.log
에 남는다. 같은 게임에 봇 프로그램이 둘 붙으면 패널의 클릭을 서로 가로채므로,
이미 하나가 돌고 있으면 나중 것은 조용히 끝난다.

하는 일은 세 가지를 계속 반복하는 것뿐이다:
  1. 패널에서 눌린 것(이벤트)을 가져와 처리한다      -> panel.PanelApp.handle
  2. 녹화 중이면 지금 위치를 녹화기에 넘긴다          -> PanelApp.tick
  3. 패널에 보여줄 내용(모델)이 바뀌었으면 보낸다     -> PanelApp.model

봇 자체(던전 주행)는 BotRunner 스레드가 돈다. 이 프로그램은 그걸
켜고 끄는 손잡이를 게임 안 패널에 달아주는 것이다.

게임을 껐다 켜도 이 프로그램은 켜둔 채로 둬도 된다. 플러그인이 다시 보이면 붙는다.
"""

import argparse
import ctypes
import json
import os
import sys
import threading
import time
from typing import Optional

from . import __plugin__, callbots, party_signal, routes, updater
from .api import Position
from .bridge import HOST, BridgeError, LuaError, MoveBridge
from .member import MemberLoop
from .panel import PanelApp
from .settings import BotSettings

POLL_SEC = 0.15             # 패널의 클릭을 가져오는 간격. 버튼이 굼뜨게 느껴지지 않을 만큼
MODEL_KEEPALIVE_SEC = 2.0   # 바뀐 게 없어도 이만큼마다 한 번은 보낸다 (게임을 다시 켰을 때 대비)
MIN_PLUGIN = (0, 5)
UPDATE_CHECK_SEC = 3600     # 새 버전 확인 간격


LOG_DIR = "logs"
LOG_MAX_BYTES = 2 * 1024 * 1024


class _Log:
    """콘솔과 파일 양쪽에 적는다.

    플러그인이 켰을 때는 콘솔이 없어서 파일이 유일한 기록이다. 파일은 켤 때마다
    이어 쓰고, 너무 커지면 .old 로 한 번 밀어낸다.
    """

    def __init__(self, port: Optional[int]):
        self.file = None
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            path = os.path.join(LOG_DIR, f"agent_{port or 'auto'}.log")
            if os.path.exists(path) and os.path.getsize(path) > LOG_MAX_BYTES:
                os.replace(path, path + ".old")
            self.file = open(path, "a", encoding="utf-8")
        except OSError:
            self.file = None

    def __call__(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        for line in str(text).splitlines() or [""]:
            try:
                print(line, flush=True)
            except Exception:
                pass                    # 콘솔이 없다 (플러그인이 창 없이 켰다)
            if self.file is not None:
                try:
                    self.file.write(f"{stamp} {line}\n")
                    self.file.flush()
                except OSError:
                    pass


def _already_running(port: Optional[int]) -> bool:
    """같은 게임(포트)에 붙은 봇 프로그램이 이미 있는가.

    이름 붙은 뮤텍스를 잡아본다. 프로세스가 끝나면 윈도우가 알아서 풀어주므로
    비정상 종료 뒤에 잠긴 채로 남지 않는다.
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 업데이트 뒤 다시 켜질 때는 앞의 프로그램이 막 끝나는 중일 수 있다. 몇 번 더 본다.
        for _ in range(6):
            handle = kernel32.CreateMutexW(None, False, f"AutoDungeonAgent_{port or 'auto'}")
            if ctypes.get_last_error() != 183:          # ERROR_ALREADY_EXISTS
                return False
            if handle:
                kernel32.CloseHandle(handle)
            time.sleep(1.0)
        return True
    except Exception:
        return False


def _process_alive(pid: Optional[int]) -> bool:
    """그 프로세스가 아직 살아 있는가. 모르면 살아 있다고 본다."""
    if not pid:
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x00100000, False, int(pid))     # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT = 아직 실행 중
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return True


def _exe_dir(pid: Optional[int]) -> str:
    """Folder of a running process' exe, "" when it cannot be read."""
    if not pid:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x1000, False, int(pid))       # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(len(buf))
        ok = kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, buf, ctypes.byref(size))
        return os.path.dirname(buf.value) if ok else ""
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _wait_game_dir(port: Optional[int], parent: Optional[int], should_quit) -> str:
    """Folder of the game this program works for: its settings depend on it. The plugin passes the game's
    process id; started by hand, wait for a game to answer and ask it."""
    if parent:
        return _exe_dir(parent)
    while not should_quit():
        bridge = _find_bridge(port)
        if bridge is not None:
            try:
                return _exe_dir(bridge.ping().get("pid"))
            except BridgeError:
                pass
        time.sleep(2.0)
    return ""


def _code_stamp() -> tuple:
    """봇 코드 파일들의 (이름, 수정 시각). 바뀌면 봇 프로그램을 다시 켠다 (게임은 그대로)."""
    base = os.path.dirname(os.path.abspath(__file__))
    out = []
    for folder, _, files in os.walk(base):
        if "__pycache__" in folder:
            continue
        for name in files:
            if name.endswith((".py", ".lua")):
                path = os.path.join(folder, name)
                try:
                    out.append((path, os.path.getmtime(path)))
                except OSError:
                    pass
    return tuple(sorted(out))


def _make_runner(settings, on_log, on_status, on_stats, on_finished):
    from .runner import BotRunner
    return BotRunner(settings, on_log=on_log, on_status=on_status, on_stats=on_stats,
                     on_finished=on_finished)


def _find_bridge(port: Optional[int]) -> Optional[MoveBridge]:
    """붙을 플러그인. 포트를 안 정했으면 지금 보이는 게임 창의 것."""
    if port is not None:
        b = MoveBridge(f"{HOST}:{port}")
        try:
            b.ping()
            return b
        except BridgeError:
            return None
    from .runner import bridge_for_window
    from .window import find_game_window
    return bridge_for_window(find_game_window())


def _plugin_too_old(bridge: MoveBridge) -> Optional[str]:
    try:
        version = str(bridge.ping().get("version", "?"))
        parts = tuple(int(x) for x in version.split(".")[:2])
    except (BridgeError, ValueError):
        return None
    if parts < MIN_PLUGIN:
        return (f"게임 안 플러그인이 v{version} 입니다. 패널은 v{MIN_PLUGIN[0]}.{MIN_PLUGIN[1]}.0 "
                "부터 됩니다 - 게임을 끄고 install_plugin.bat 을 실행한 뒤 다시 켜세요.")
    return None


def _watch_f8(app: PanelApp) -> None:
    """F8 비상 정지 (게임 안 패널을 못 누를 상황용)."""
    try:
        from pynput import keyboard
    except ImportError:
        print("pynput 이 없어 F8 비상 정지는 쓸 수 없습니다. 패널의 '중지'를 쓰세요.")
        return

    def on_press(key):
        if key == keyboard.Key.f8 and app.running():
            app.tell("F8 감지 - 중지합니다.")
            app.stop()

    listener = keyboard.Listener(on_press=on_press)
    listener.daemon = True
    listener.start()


def _season(bridge: MoveBridge) -> Optional[str]:
    """게임의 현재 시즌 번호. 못 읽으면 None (그러면 마지막으로 알던 시즌을 쓴다)."""
    try:
        text = bridge.lua("return tostring(package.loaded['ui.view_model.season_vm']"
                          ".GetCurrentSeasonId())")
    except (BridgeError, LuaError):
        return None
    try:
        return str(int(float(text)))
    except (TypeError, ValueError):
        return None


def _position(bridge: MoveBridge) -> Optional[Position]:
    try:
        s = bridge.state()
    except BridgeError:
        return None
    if not s.get("ready") or not s.get("has_pos") or s.get("ui_loading"):
        return None
    try:
        return Position(float(s["x"]), float(s["y"]), float(s["z"]))
    except (KeyError, TypeError, ValueError):
        return None


def _start_call_bots(bridge: MoveBridge, app: PanelApp) -> None:
    """녹화 중 '봇 불러오기': 그 자리에서 2단 점프 -> 부유(Q)로 봇들을 불러오고, 그 자리를 'callbots' 지점으로 찍는다.

    5초쯤 걸리므로 따로 돌린다 (그동안 패널이 멈추지 않게). 그동안 점프·부유 감지는 점으로 찍지 않는다.
    """
    rec = app.recorder
    if not rec.active:
        app.tell("녹화 중일 때만 쓸 수 있습니다")
        return
    if rec.hold_jumps:
        return                              # 이미 하는 중
    pos = _position(bridge)
    since = time.time()
    rec.hold_jumps = True

    def work():
        try:
            ok = callbots.call_bots(bridge, app.tell)
            time.sleep(0.5)                 # 마지막 점프·부유 감지가 들어올 때까지
            app.tell(rec.add_callbots(pos, since) if ok else "[녹화] 봇 불러오기가 안 돼서 지점을 찍지 않았습니다")
        finally:
            rec.hold_jumps = False

    threading.Thread(target=work, name="call_bots", daemon=True).start()


def run(port: Optional[int] = None, should_quit=lambda: False,
        parent: Optional[int] = None) -> int:
    say = _Log(port)
    locked = False

    holder = {"bridge": None}           # 파티원 루프가 '지금 붙어 있는 게임'을 보는 곳

    def make_member(settings, on_log, on_status):
        return MemberLoop(lambda: holder["bridge"], settings, _make_runner, on_log, on_status)

    game_dir = _wait_game_dir(port, parent, should_quit)
    app = PanelApp(BotSettings.load_for_game(game_dir) if game_dir else BotSettings.load(),
                   _make_runner, say=say, make_member=make_member)
    _watch_f8(app)

    bridge: Optional[MoveBridge] = None
    last_sent, last_sent_at = None, 0.0

    def read_box(label: str) -> Optional[str]:
        try:
            text, why = bridge.box_text(label) if bridge is not None else (None, "no game")
        except (BridgeError, LuaError) as e:
            text, why = None, str(e)
        if text is None:
            say(f"[공유] '{label}' 칸을 화면에서 찾지 못했습니다: {why}")
        return text
    app.read_box = read_box
    waiting_note, old_note = False, None
    was_running = False
    season_known, season_retry = False, 0.0
    dessert_at = 0.0
    seal_at = 0.0
    class_at = 0.0
    loot_at = 0.0
    shop_poll_until = 0.0       # '구매 목록' 창을 열면 상점 목록을 받을 때까지 묻는다
    tag_check_at = 0.0
    jump_capture = False        # 녹화 중 점프 잡기가 게임에 켜져 있다
    update = {"url": "", "busy": False, "done": False}
    update_at = 0.0
    code_stamp, code_at, code_note = _code_stamp(), 0.0, False

    def check_update():
        try:
            found = updater.check()
            if found:
                app.update_version, update["url"], app.update_plugin = found
                say(f"[업데이트] 새 버전 v{found[0]} 이 있습니다. 패널 맨 위의 [업데이트] 버튼으로 받을 수 있습니다."
                    + (" (게임 안 플러그인도 바뀌어 게임을 다시 켜야 합니다)" if app.plugin_restart(found[2]) else ""))
        except Exception as e:
            say(f"[업데이트] 확인하지 못했습니다: {type(e).__name__}")
        finally:
            update["busy"] = False

    def apply_update():
        try:
            note = updater.apply(update["url"])
            say("[업데이트] " + note)
            app.update_note = note + " - 오토던전 프로그램을 다시 켭니다..."
            update["done"] = True
        except Exception as e:
            app.update_note = f"업데이트하지 못했습니다: {e}"
            say("[업데이트] " + app.update_note)
        finally:
            update["busy"] = False
    say("오토던전 봇 프로그램. 게임 안에서 Stellar 메뉴의 '오토던전'을 여세요."
        + ("" if parent else " (종료: Ctrl+C)"))

    while not should_quit():
        holder["bridge"] = bridge
        # 게임이 켠 봇은 게임이 꺼지면 같이 끝난다 (혼자 남아 있을 이유가 없다).
        if parent and bridge is None and not _process_alive(parent):
            say("게임이 꺼졌습니다. 봇 프로그램도 끝냅니다.")
            break
        if bridge is None:
            bridge = _find_bridge(port)
            if bridge is None:
                if not waiting_note:
                    waiting_note = True
                    say("게임(플러그인)을 기다리는 중...")
                time.sleep(2.0)
                continue
            old = _plugin_too_old(bridge)
            if old:
                if old != old_note:
                    old_note = old
                    say(old)
                bridge = None
                time.sleep(5.0)
                continue
            # 한 게임에는 봇 프로그램 하나만. 포트는 붙고 나서야 확실히 알 수 있어서
            # (포트를 안 정하고 켠 경우) 여기서 확인한다.
            if not locked:
                try:
                    bridge_port = int(bridge.url.rsplit(":", 1)[1])
                except (IndexError, ValueError):
                    bridge_port = port
                if _already_running(bridge_port):
                    say("이 게임에 붙은 봇 프로그램이 이미 돌고 있습니다. 이쪽은 끝냅니다.")
                    return 3
                locked = True
            waiting_note, old_note = False, None
            last_sent = None
            try:
                app.plugin_version = str(bridge.ping().get("version", "0"))
            except BridgeError:
                pass
            try:
                note = updater.sync_plugins(__plugin__)
                if note:
                    say("[업데이트]" + note)
            except OSError as e:
                say(f"[업데이트] 게임 안 플러그인을 확인하지 못했습니다: {e}")
            season_known = False
            say(f"게임에 연결했습니다 ({bridge.url})")

        # 새 버전 확인 (한 시간마다, 스레드에서). 받기는 패널의 버튼으로만.
        if not update["busy"] and time.time() >= update_at:
            update_at = time.time() + UPDATE_CHECK_SEC
            update["busy"] = True
            threading.Thread(target=check_update, daemon=True).start()
        if app.want_update:
            app.want_update = False
            if app.running() or app.member_in_run() or app.recorder.active:
                app.update_note = "봇이 돌거나 녹화하는 중에는 업데이트할 수 없습니다. 멈춘 뒤 누르세요."
            elif not update["busy"] and update["url"]:
                update["busy"] = True
                app.update_note = "업데이트 받는 중..."
                threading.Thread(target=apply_update, daemon=True).start()
        # 봇 코드가 바뀌었으면(업데이트 파일을 직접 넣었을 때) 쉬는 동안 알아서 다시 켠다.
        # 도는 중이나 녹화 중이면 끝날 때까지 기다린다.
        if not update["done"] and time.time() >= code_at:
            code_at = time.time() + 2.0
            if _code_stamp() != code_stamp:
                if app.running() or app.member_in_run() or app.recorder.active:
                    if not code_note:
                        code_note = True
                        app.update_note = "봇 코드가 바뀌었습니다. 지금 판(녹화)이 끝나면 다시 켜서 적용합니다."
                else:
                    time.sleep(1.0)              # 파일을 여러 개 넣는 중일 수 있다
                    app.update_note = "봇 코드가 바뀌어 봇 프로그램을 다시 켭니다..."
                    say("[업데이트] 봇 코드가 바뀌었습니다. 다시 켭니다.")
                    update["done"] = True
        if update["done"]:
            try:
                bridge.ui_model(json.dumps(app.model(), ensure_ascii=False, sort_keys=True))
            except BridgeError:
                pass
            app.shutdown()
            updater.relaunch(port or (int(bridge.url.rsplit(":", 1)[1]) if bridge else None), parent)
            say("[업데이트] 새 봇 프로그램을 켰습니다. 이쪽은 끝냅니다.")
            return 0

        try:
            # 시즌은 로그인한 뒤에야 읽힌다. 읽힐 때까지 가끔 물어본다.
            if not season_known and time.time() >= season_retry:
                season_retry = time.time() + 5.0
                season = _season(bridge)
                if season is not None:
                    season_known = True
                    app.set_season(season)
                    say(f"현재 시즌: {season}")

            # 디저트 개수와 효과. 패널의 스위치 옆에 보여준다 (먹었는지 눈으로 확인하는 곳).
            if time.time() >= dessert_at:
                dessert_at = time.time() + 2.0
                try:
                    # 로딩 화면에서는 게임이 Lua 를 돌리지 않아 3초를 기다리다 실패한다.
                    # 그동안 패널 쪽 응답이 굳으므로 그때는 묻지 않는다.
                    st = bridge.state()
                    # 파티 역할도 여기서 같이 본다. 파티원이면 패널이 통째로 달라진다.
                    from .runner import party_role_of
                    app.set_role(party_role_of(st))
                    if st.get("char_name"):
                        if not app.char_name:
                            # 설치할 때 예전 오토던전에서 옮겨 온 녹화에 녹화자 이름을 적는다 (한 번)
                            n = routes.claim_migrated(str(st.get("char_name")), app.waypoint_dir)
                            if n:
                                say(f"[공유] 예전에 녹화한 웨이포인트 {n}개에 녹화자 '{st.get('char_name')}' 을 적었습니다")
                        app.char_name = str(st.get("char_name"))
                    # 직업 (웨이포인트를 올릴 때와 판 결과를 직업별로 셀 때). 바꿀 수 있어서 30초마다.
                    if st.get("in_world") and not st.get("ui_loading") and time.time() >= class_at:
                        class_at = time.time() + 30.0
                        try:
                            my = bridge.my_class()
                            if my:
                                app.my_class = my
                                from . import routes as _routes
                                _routes.MY_CLASS = my
                        except LuaError:
                            pass
                    if st.get("in_world") and not st.get("ui_loading"):
                        app.dessert = bridge.dessert_state()
                        # 공명 인장 개수 (자동 구매 스위치 옆에 보여준다). 자주 바뀌지 않아 10초마다.
                        if time.time() >= seal_at:
                            seal_at = time.time() + 10.0
                            from .shop import SEAL_ITEM
                            app.seals = bridge.item_count(SEAL_ITEM)
                        # 봇이 비정상으로 끝나면 파티 설명에 표시가 남는다. 파티원 봇이 그걸 보고
                        # 손으로 들어간 판을 따라 돌지 않게, 도는 중이 아닐 때 보이면 지운다.
                        if app.role == "leader" and not app.running() and time.time() >= tag_check_at:
                            tag_check_at = time.time() + 10.0
                            desc = bridge.team_desc()[2]
                            if party_signal.read(desc) is not None:
                                bridge.set_team_desc(party_signal.strip(desc))
                                say("[파티] 지난 실행이 남긴 파티 설명의 표시를 지웠습니다")
                except (BridgeError, LuaError):
                    pass                # 다음에 다시 읽는다.

            # Which equipment the picked dungeon can give (reserve tab). Read once per dungeon, level and class.
            need = app.loot_need()
            if need is not None and time.time() >= loot_at:
                loot_at = time.time() + 5.0
                try:
                    st = bridge.state()
                    if st.get("in_world") and not st.get("ui_loading"):
                        app.loot_table[need] = bridge.dungeon_loot(need[0], need[1])[1]
                except (BridgeError, LuaError):
                    pass

            if shop_poll_until:
                if time.time() > shop_poll_until:
                    shop_poll_until = 0.0
                    if app.shop_list is None:
                        app.shop_list = []
                else:
                    try:
                        from .shop import SEAL_ITEM
                        got = bridge.season_shop_list(SEAL_ITEM)
                        if got is not None:
                            app.shop_list = got
                            shop_poll_until = 0.0
                    except (BridgeError, LuaError):
                        pass

            reply = bridge.ui_events()
            for e in reply.get("events", []):
                if str(e.get("id", "")) == "open:shop":
                    # 상점 목록은 게임에 요청한 뒤 조금 있다 온다 - 아래에서 받을 때까지 묻는다
                    try:
                        bridge.season_shop_fetch()
                        shop_poll_until = time.time() + 8.0
                    except (BridgeError, LuaError):
                        pass
                if str(e.get("id", "")) == "rec_callbots":
                    _start_call_bots(bridge, app)       # 게임에 시켜야 해서 여기서 처리한다
                    continue
                app.handle(str(e.get("id", "")), str(e.get("value", "")))

            # 녹화하는 동안은 게임 안에서 점프를 잡아 둔다. 지금 위치를 넘기기 전에 가져와야
            # 점프 지점이 그 뒤에 걸어간 점보다 앞에 놓인다.
            if app.recorder.active:
                if not jump_capture:
                    try:
                        bridge.rec_jumps_start()
                        jump_capture = True
                    except LuaError:
                        pass
                else:
                    try:
                        for x, y, z, kind in bridge.rec_jumps_take():
                            if kind == "flow":
                                note = app.recorder.add_flow(Position(x, y, z))
                            else:
                                note = app.recorder.add_jump(Position(x, y, z))
                            if note:
                                app.tell(note)
                    except LuaError:
                        pass
            elif jump_capture:
                jump_capture = False
                try:
                    bridge.rec_jumps_stop()
                except LuaError:
                    pass
            app.tick(_position(bridge) if app.recorder.active else None)

            # 봇이 방금 끝났으면 패널의 '정지됨' 표시를 풀어준다 (다음 시작을 기다리지 않고).
            running = app.running() or app.member_in_run()
            if was_running and not running:
                bridge.resume()
            was_running = running

            model = json.dumps(app.model(), ensure_ascii=False, sort_keys=True)
            now = time.time()
            # 플러그인이 모델을 잃었으면(게임 재시작) 바뀐 게 없어도 다시 보낸다.
            if model != last_sent or now - last_sent_at >= MODEL_KEEPALIVE_SEC \
                    or not reply.get("has_model", True):
                bridge.ui_model(model)
                last_sent, last_sent_at = model, now
        except BridgeError as e:
            say(f"게임과의 연결이 끊겼습니다: {e}")
            if app.recorder.active:
                say("  녹화는 그대로 들고 있습니다. 게임이 다시 연결되면 이어서 찍습니다.")
            bridge = None
            jump_capture = False        # 게임을 다시 켜면 타이머도 없어진다
            time.sleep(1.0)
            continue
        time.sleep(POLL_SEC)

    app.shutdown()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="bpsr_runner.agent")
    p.add_argument("--port", type=int, help="붙을 플러그인의 포트 (게임을 여러 개 띄웠을 때)")
    p.add_argument("--parent", type=int, help="이 프로세스(게임)가 꺼지면 같이 끝낸다")
    args = p.parse_args(argv)
    try:
        return run(args.port, parent=args.parent)
    except KeyboardInterrupt:
        print("종료합니다.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
