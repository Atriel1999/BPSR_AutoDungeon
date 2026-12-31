"""Stellar.BotBridge 플러그인 클라이언트 (키 입력 없는 이동).

게임 안에서 도는 플러그인(stellar_bridge/)이 127.0.0.1:8990 에 열어둔 로컬 API를
부른다. 플러그인은 게임이 매 프레임 읽는 '이동 스틱' 값을 바꿔치기해서 캐릭터를
걷게 한다. 키를 누르지 않는다.

키 입력 방식과 달라지는 점:
  - 방향을 카메라 축으로 직접 변환한다 -> 캘리브레이션이 필요 없다.
    (워프로 시점이 바뀌어도 상관없다)
  - 8방향이 아니라 임의 각도로 간다.
  - 게임 창이 포커스를 잃어도 움직인다.

안전장치: /move 에는 유효 시간(ttl)이 붙는다. 봇이 계속 다시 보내줘야 하고,
봇이 죽으면 캐릭터는 ttl 안에 스스로 멈춘다.

이동만 맡는다. F 상호작용, 자동공격, UI 클릭은 여전히 키/마우스다.
"""

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

import requests

from .geometry import Vec2

HOST = "http://127.0.0.1"
FIRST_PORT = 8990
PORT_COUNT = 10          # 게임 클라이언트마다 8990부터 빈 포트를 하나씩 잡는다
DEFAULT_URL = f"{HOST}:{FIRST_PORT}"

# 플러그인이 요구하는 헤더. 브라우저에 열린 웹페이지가 이 API를 못 부르게 막는 용도다.
HEADERS = {"X-Bot-Bridge": "1"}


class BridgeError(RuntimeError):
    pass


class LuaError(RuntimeError):
    """게임 안에서 돌린 Lua 코드가 오류를 냈다 (문법 오류 포함). 브리지 자체는 멀쩡하다."""


# 지금 떠 있는 상호작용 프롬프트([F] 목록)를 한 줄에 하나씩 돌려준다.
# 게임이 F 키를 처리할 때 보는 것과 같은 목록이다 (채집 플러그인이 쓰는 방식).
_INTERACTIONS_LUA = """
local data = Z.DataMgr.Get("interaction_data")
if data == nil then return "" end
local list = data:GetData()
if list == nil then return "" end
local out = {}
for i = 1, #list do
  local e = list[i]
  pcall(function()
    local uuid, cfg, seat = e:GetUuid(), e:GetInteractionCfgId(), e:GetSeatGroupIndex()
    local cond = Z.InteractionMgr:CheckCondition(uuid, cfg, seat, false)
    local px, pz = "", ""
    pcall(function()
      local q = Z.EntityMgr:GetEntity(uuid):GetLocalAttrVirtualPos()
      px, pz = string.format("%.2f", q.x or q[1]), string.format("%.2f", q.z or q[3])
    end)
    out[#out + 1] = table.concat({tostring(uuid), tostring(cfg), tostring(e:GetTemplateId()),
                                  tostring(seat), tostring(e:GetReplaceBtnId()),
                                  cond and "1" or "0", px, pz}, "|")
  end)
end
return table.concat(out, ";")
"""

# 프롬프트 하나를 실행한다 (= 그 항목에 대고 F를 누른 것). WANT 가 0이면 조건이 맞는
# 첫 항목을, 아니면 uuid 가 같은 항목을 고른다. 실행했으면 그 uuid, 아니면 빈 문자열.
_INTERACT_LUA = """
local want = %d
local data = Z.DataMgr.Get("interaction_data")
if data == nil then return "" end
local list = data:GetData()
if list == nil then return "" end
local chosen = nil
for i = 1, #list do
  local e = list[i]
  local uuid, cfg, seat = e:GetUuid(), e:GetInteractionCfgId(), e:GetSeatGroupIndex()
  if want ~= 0 then
    if uuid == want then chosen = e break end
  elseif Z.InteractionMgr:CheckCondition(uuid, cfg, seat, false) then
    chosen = e break
  end
end
if chosen == nil then return "" end
Z.InteractionMgr:BeginInteraction(chosen:GetUuid(), chosen:GetInteractionCfgId(),
                                  chosen:GetTemplateId(), chosen:GetSeatGroupIndex())
return tostring(chosen:GetUuid())
"""


# 게임에 시키는 동작 모음 (lua/actions.lua). 게임 안에 전역 테이블로 한 번 올려두고
# 그 뒤로는 짧은 호출만 보낸다.
_ACTIONS_PATH = os.path.join(os.path.dirname(__file__), "lua", "actions.lua")
_ACT_CALL = ("local a = rawget(_G, '__bb_act') "
             "if a == nil or a.version ~= %d then return '__missing__' end "
             "return a.%s")
_actions_cache = {"mtime": None, "version": 0, "code": ""}


def _actions() -> Tuple[int, str]:
    """actions.lua 의 (버전, 코드). 파일이 바뀌었으면 다시 읽는다.

    버전은 파일 안의 "A.version = N" 에서 읽는다. 예전에는 같은 숫자를 여기에도
    따로 적어뒀는데, 봇을 켜둔 채 파일만 새 버전으로 바뀌면 둘이 어긋났다:
    메모리의 옛 숫자로 확인 -> 파일(새 숫자)을 올림 -> 여전히 '버전이 다르다' ->
    "올리지 못했습니다". 그 판은 직접 동작이 전부 기존 방식으로 떨어졌다.
    숫자를 한 군데(파일)에만 두면 어긋날 수가 없다.
    """
    mtime = os.path.getmtime(_ACTIONS_PATH)
    if _actions_cache["mtime"] != mtime:
        with open(_ACTIONS_PATH, encoding="utf-8") as f:
            code = f.read()
        m = re.search(r"^A\.version\s*=\s*(\d+)", code, re.MULTILINE)
        if not m:
            raise BridgeError("actions.lua 에서 A.version 을 찾지 못했습니다")
        _actions_cache.update(mtime=mtime, version=int(m.group(1)), code=code)
    return _actions_cache["version"], _actions_cache["code"]


def _to_int(text: str) -> int:
    """Lua 가 찍어준 숫자. 정수면 그대로, "12.0" 꼴이면 소수부를 버린다."""
    try:
        return int(text)
    except ValueError:
        return int(float(text))


def parse_boss_cd(text: str) -> Tuple[int, List[dict]]:
    """actions.lua boss_cd() 의 응답을 (서버 시각 ms, 항목 목록)으로."""
    head, _, body = text.partition("|")
    try:
        now = _to_int(head)
    except ValueError:
        return 0, []
    entries = []
    for chunk in body.split(";"):
        if not chunk:
            continue
        entry = {}
        for pair in chunk.split(","):
            key, sep, value = pair.partition("=")
            if not sep:
                continue
            try:
                entry[key] = float(value) if "." in value else int(value)
            except ValueError:
                entry[key] = value
        if entry:
            entries.append(entry)
    return now, entries


def deadly_remaining(now_ms: int, entry: dict) -> Optional[float]:
    """즉사 패턴 예고 항목 하나에서 '터질 때까지 남은 시간(초)'. 계산할 수 없으면 None.

    beginTime(쿨다운이 시작된 서버 시각) + duration(쿨다운 길이)이 터지는 시각이다.
    서버 시각은 ms 인데 값마다 단위가 섞여 올 수 있어서 크기로 맞춘다: 시각이 1e11
    보다 작으면 초, 길이가 1000보다 작으면 초로 본다 (1초도 안 되는 쿨다운은 없다).
    """
    begin, duration = entry.get("beginTime"), entry.get("duration")
    if not isinstance(begin, (int, float)) or not isinstance(duration, (int, float)):
        return None
    if begin <= 0 or duration <= 0 or now_ms <= 0:
        return None
    begin_ms = begin * 1000.0 if begin < 1e11 else float(begin)
    duration_ms = duration * 1000.0 if duration < 1000 else float(duration)
    return (begin_ms + duration_ms - now_ms) / 1000.0


class MoveBridge:
    def __init__(self, url: str = DEFAULT_URL, timeout: float = 1.0):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(HEADERS)

    def _get(self, path: str, **params) -> dict:
        return self._call(path, params)

    def _call(self, path: str, params: Optional[dict] = None,
              body: Optional[bytes] = None, timeout: Optional[float] = None) -> dict:
        read_timeout = timeout or self.timeout
        try:
            # 연결 제한은 짧게 둔다. 플러그인이 없을 때 윈도우는 로컬 포트 접속을
            # 바로 거절하지 않고 한참 붙잡고 있어서, 그대로 두면 확인할 때마다 멈칫한다.
            limits = (min(0.3, self.timeout), read_timeout)
            if body is None:
                resp = self._session.get(self.url + path, params=params or None,
                                         timeout=limits)
            else:
                resp = self._session.post(self.url + path, data=body, timeout=limits)
            data = resp.json()
        except requests.ConnectionError as e:
            # 예외 원문에는 객체 주소 같은 게 섞여 있어 읽기도 나쁘고 매번 달라진다.
            raise BridgeError("플러그인이 응답하지 않습니다 (게임이 꺼져 있거나 "
                              "플러그인이 로드되지 않음)") from e
        except requests.Timeout as e:
            raise BridgeError(f"플러그인 응답이 늦습니다 ({path})") from e
        except Exception as e:
            raise BridgeError(f"브리지 호출 실패 ({path}): {type(e).__name__}") from e
        if resp.status_code != 200 or not data.get("ok"):
            raise BridgeError(f"브리지 오류 ({path}): {data.get('error', resp.status_code)}")
        return data

    # --- 명령 --------------------------------------------------------------

    def state(self) -> dict:
        return self._get("/state")

    def ping(self) -> dict:
        """누구인지 (version, port, pid). 구버전 플러그인은 port/pid 가 없다."""
        return self._get("/ping")

    def enemies(self, radius: Optional[float] = None,
                dicts: Optional[str] = None) -> dict:
        """게임 클라이언트가 지금 알고 있는 몬스터 목록 (플러그인 0.3.0 이상).

        걸러내지 않은 원본이다: 죽은 것, 위치를 모르는 것, 소환수도 들어 있고
        항목마다 표시(boss, summon, belong_player, ...)가 붙어 있다. 무엇을 적으로
        볼지는 game_api.usable_enemy 가 정한다.

        radius: 내 캐릭터에서 이 거리 안의 것만.
        dicts : 게임의 어느 목록을 볼지 ("MonsterDict,BossDict" 가 기본. 진단용으로
                "NpcDict", "EntityDict" 같은 것도 된다).
        """
        params = {}
        if radius:
            params["r"] = f"{radius:.1f}"
        if dicts:
            params["dicts"] = dicts
        # 게임이 다음 프레임에 답한다. 프레임이 느릴 때를 봐서 조금 넉넉히 기다린다.
        return self._call("/enemies", params, timeout=2.0)

    def ui_model(self, model_json: str) -> None:
        """게임 안 패널에 보여줄 내용을 통째로 보낸다 (panel.PanelApp.model 을 JSON 으로)."""
        self._call("/ui/model", body=model_json.encode("utf-8"))

    def ui_events(self) -> dict:
        """패널에서 눌린 것들. {"events": [{"id", "value"}, ...], "has_model", "stop_requested"}

        한 번 가져가면 플러그인 쪽에서는 지워진다. 이 호출이 '봇 프로그램이 살아 있다'는
        신호이기도 해서, 몇 초 동안 안 부르면 패널이 '연결 안 됨'으로 바뀐다.
        """
        return self._get("/ui/events")

    def resume(self) -> None:
        """게임 안에서 누른 '봇 정지'를 푼다. 봇을 새로 시작할 때 부른다."""
        try:
            self._get("/resume")
        except BridgeError:
            pass        # 구버전 플러그인에는 없다. 정지 버튼도 없으니 풀 것도 없다.

    def lua(self, code: str) -> Optional[str]:
        """게임의 Lua 상태에서 코드를 실행하고, return 한 값을 문자열로 돌려준다.

        값은 Lua 쪽에서 tostring() 된다. return 이 없거나 nil 이면 None.
        숫자/불리언이 필요하면 받는 쪽에서 바꾼다 ("42" -> 42, "true" -> True).

        코드가 오류를 내면 LuaError, 브리지에 문제가 있으면 BridgeError.
        게임의 메인 스레드에서 한 프레임 안에 돌기 때문에 오래 걸리는 코드는
        게임을 그만큼 멈춘다. 짧게 쓸 것.
        """
        try:
            data = self._call("/lua", body=code.encode("utf-8"), timeout=5.0)
        except BridgeError as e:
            if "unknown path" in str(e) or "GET only" in str(e):
                raise BridgeError("플러그인이 구버전이라 Lua를 못 돌립니다. "
                                  "게임을 재시작하면 새 버전이 로드됩니다.") from e
            raise
        if not data.get("lua_ok"):
            raise LuaError(data.get("result") or "알 수 없는 Lua 오류")
        return data.get("result")

    # --- 상호작용 (F) ------------------------------------------------------

    def interactions(self) -> List[dict]:
        """지금 떠 있는 상호작용 프롬프트. 없으면 빈 리스트.

        화면의 [F] 말풍선을 그림으로 찾는 것과 같은 정보를 게임에서 직접 읽는다.
        창이 가려져 있어도, 이펙트가 겹쳐도 상관없다.

        각 항목: uuid(대상), cfg, tpl, seat, btn(버튼 종류), cond(지금 실행 가능한가),
        x, z(대상의 위치 - 못 읽으면 None)

        위치가 필요한 이유: 워프 직후에는 떠나온 자리의 F 가 잠깐 목록에 남아 있다. '조건이 맞는 첫 항목'을
        누르면 그걸 누르게 된다 (황폐한 정원 73번: '윌다 부르기' 대신 남아 있던 '윌다의 기원 듣기').
        """
        text = self.lua(_INTERACTIONS_LUA) or ""
        out = []
        for line in text.split(";"):
            parts = line.split("|")
            if len(parts) not in (6, 8):
                continue
            try:
                item = {"uuid": _to_int(parts[0]), "cfg": _to_int(parts[1]),
                        "tpl": _to_int(parts[2]), "seat": _to_int(parts[3]),
                        "btn": _to_int(parts[4]), "cond": parts[5] == "1", "x": None, "z": None}
                if len(parts) == 8 and parts[6] and parts[7]:
                    item["x"], item["z"] = float(parts[6]), float(parts[7])
                out.append(item)
            except ValueError:
                continue
        return out

    def interact(self, uuid: int = 0) -> bool:
        """떠 있는 프롬프트를 실행한다 — F를 누른 것과 같다. 실행했으면 True.

        uuid 를 주면 그 대상만, 안 주면 실행 가능한 첫 항목을 고른다.
        프롬프트가 없으면 아무것도 하지 않고 False.
        """
        return bool(self.lua(_INTERACT_LUA % int(uuid)))

    # --- 게임에 시키는 동작 (lua/actions.lua) ------------------------------

    def act(self, call: str) -> Optional[str]:
        """actions.lua 의 함수를 부른다. 예: act("leave()"), act("auto_battle(true)")

        게임을 껐다 켜면 올려둔 테이블이 사라진다. 없으면 다시 올리고 한 번 더 부른다.
        """
        version, source = _actions()
        code = _ACT_CALL % (version, call)
        result = self.lua(code)
        if result == "__missing__":
            self.lua(source)
            result = self.lua(code)
            if result == "__missing__":
                raise BridgeError("게임에 동작 모음(actions.lua)을 올리지 못했습니다")
        return result

    def enter_dungeon(self, dungeon_id: int, select_type: int = 1,
                      master_diff: int = 0) -> bool:
        """던전 입장을 요청한다 (극한 공간 창에서 '던전 입장'을 누른 것과 같다).

        요청을 '시작'만 한다. 실제로 들어갔는지는 state()["scene"] 으로 확인할 것.
        select_type 1 = 1인/2인.
        """
        return self.act(f"enter({int(dungeon_id)}, {int(select_type)}, {int(master_diff)})") == "started"

    def start_dungeon(self) -> bool:
        """던전 안에서 시작을 요청한다 (장치 조사 -> '던전 오픈'). 파티장만 된다.
        됐는지는 state()["dungeon_flow"] == "Playing" 으로 확인할 것."""
        return self.act("start_dungeon()") == "started"

    def leave_dungeon(self) -> bool:
        """던전에서 나가기를 요청한다. 됐는지는 state()["scene"] 으로 확인할 것."""
        return self.act("leave()") == "started"

    def join_pending(self) -> bool:
        """파티원: 파티장의 던전 입장 확인 창이 지금 떠 있는가."""
        return self.act("join_pending()") == "1"

    def join_handled(self) -> bool:
        """파티원: 떠 있는 입장 확인을 자동 수락 플러그인이 이미 받았는가."""
        return self.act("join_handled()") == "1"

    def reply_join(self, agree: bool = True) -> bool:
        """파티원: 파티장의 입장 요청에 답한다 ('확인' 버튼)."""
        return self.act(f"reply_join({'true' if agree else 'false'})") == "started"

    def team_desc(self) -> Tuple[bool, bool, str]:
        """파티 설명: (내가 파티장인가, 파티 중인가, 설명 글)."""
        text = self.act("team_desc()") or "0|0|"
        leader, _, rest = text.partition("|")
        in_team, _, desc = rest.partition("|")
        return leader == "1", in_team == "1", desc

    def set_team_desc(self, desc: str) -> str:
        """파티 설명을 바꾼다 (파티장만). "started" / "same" / "not_leader" / "no_team".

        요청을 '시작'만 한다. 바뀌었는지는 team_desc() 로 확인할 것.
        """
        quoted = '"' + desc.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ") + '"'
        return self.act(f"team_desc_set({quoted})") or ""

    def team_refresh(self) -> None:
        """파티 정보를 서버에서 다시 받아오게 한다."""
        self.act("team_refresh()")

    def auto_battle_state(self) -> Optional[bool]:
        """자동전투가 켜져 있는가. 알 수 없으면 None."""
        r = self.act("auto_battle_state()")
        return {"true": True, "false": False}.get(r or "")

    def auto_battle(self, on: bool) -> Optional[bool]:
        """자동전투를 켜거나 끈다. 바뀐 뒤의 상태를 돌려준다 (알 수 없으면 None).

        H 키와 달리 토글이 아니다. 이미 원하는 상태면 아무것도 하지 않는다.
        """
        r = self.act(f"auto_battle({'true' if on else 'false'})")
        return {"true": True, "false": False}.get(r or "")

    def revive_self(self) -> Optional[str]:
        """쓰러졌을 때 '제자리 부활'이 가능하면 요청한다. 요청했으면 'id|이름', 아니면 None."""
        r = self.act("revive_self()")
        return r or None

    def jump(self, hold: float = 0.08) -> None:
        """한 번 점프한다 (스페이스를 짧게 누른 것과 같다).

        게임의 점프는 '누름'과 '뗌'이 따로다. 떼지 않으면 누르고 있는 것으로 처리돼
        계속 떠오르므로, 누른 뒤에는 무슨 일이 있어도 뗀다.
        """
        self.act("jump_button(true)")
        try:
            time.sleep(hold)
        finally:
            try:
                self.act("jump_button(false)")
            except (BridgeError, LuaError):
                # 떼는 호출이 실패하면 한 번 더 해본다. 그래도 안 되면 봇이 끝날 때
                # release_actions 가 뗀다.
                time.sleep(0.2)
                self.act("jump_button(false)")

    def rush(self, hold: float = 0.1) -> None:
        """대시 버튼을 한 번 누른다 (Shift 를 짧게 누른 것과 같다).

        걷는 중에 누르면 대시한 뒤 달리기 모드가 된다. 점프와 마찬가지로 누른 뒤에는
        무슨 일이 있어도 뗀다.
        """
        self.act("rush_button(true)")
        try:
            time.sleep(hold)
        finally:
            try:
                self.act("rush_button(false)")
            except (BridgeError, LuaError):
                time.sleep(0.2)
                self.act("rush_button(false)")

    def rec_jumps_start(self) -> None:
        """녹화 중 점프 잡기를 켠다 (게임 안 프레임 타이머)."""
        self.act("rec_jumps_start()")

    def rec_jumps_take(self) -> List[Tuple[float, float, float, str]]:
        """그사이 점프·부유한 자리들 (x, y, z, kind). 가져가면 비워진다."""
        text = self.act("rec_jumps_take()") or ""
        out = []
        for item in text.split(";"):
            parts = item.split(",")
            if len(parts) in (3, 4):
                try:
                    kind = parts[3] if len(parts) == 4 and parts[3] else "jump"
                    out.append((float(parts[0]), float(parts[1]), float(parts[2]), kind))
                except ValueError:
                    pass
        return out

    def rec_jumps_stop(self) -> None:
        self.act("rec_jumps_stop()")

    def jump_at(self, x: float, z: float, radius: float = 0.5, pass_radius: float = 2.0,
                ttl: float = 4.0, rescue_y: Optional[float] = None) -> None:
        """(x, z) 에 닿는 순간 게임이 직접 뛰게 걸어 둔다 (게임 안 프레임 타이머, 60fps 기준 ttl 초).

        rescue_y: 뛴 뒤 낙하 중에 이 높이 아래로 내려가면(모자라서 떨어지는 중) 공중에서 한 번 더 뛴다.
        """
        ry = "nil" if rescue_y is None else f"{rescue_y:.3f}"
        self.act(f"jump_at({x:.3f}, {z:.3f}, {radius:.2f}, {pass_radius:.2f}, {int(ttl * 60)}, {ry})")

    def flow_at(self, x: float, z: float, radius: float = 0.5, pass_radius: float = 2.0,
                ttl: float = 4.0) -> None:
        """(x, z) 에 닿는 순간 2단 점프 -> 부유(Q) 를 게임 안에서 순서대로 실행한다."""
        self.act(f"flow_at({x:.3f}, {z:.3f}, {radius:.2f}, {pass_radius:.2f}, {int(ttl * 60)})")

    def flow_start(self) -> str:
        """부유를 시작한다 (PC 의 Q 와 같다, 키 입력 없음)."""
        return self.act("flow_start()") or ""

    def phantom_dash(self, on: bool = True) -> str:
        """팬텀 대시를 시작하거나 끈다 (PC 의 E 와 같다, 키 입력 없음)."""
        return self.act(f"phantom_dash({'true' if on else 'false'})") or ""

    def glide(self, on: bool = True) -> str:
        """활강을 켠다/끈다 (PlayerInputController:Glide). 부유 중에 켜면 활강 상태(17)가 된다 - 사용자가 부유 중
        공격을 눌러 들어가는 그 상태. 활강에서 전진하면 수직으로 내려간다 (사용자 설명). actions 의 phantom_dash 와 같은 호출."""
        return self.act(f"phantom_dash({'true' if on else 'false'})") or ""

    def flow_exit(self) -> str:
        """부유를 끝내고 내려온다 (PC 의 Q 와 같다, 키 입력 없음). "ok" / "not_flow"."""
        return self.act("flow_exit()") or ""

    def use_extra_skill(self, force: bool = False) -> Optional[str]:
        """추가 스킬(~) 슬롯에 활성화된 스킬이 있으면 사용한다. 사용했으면 'slot|skill', 아니면 None."""
        r = self.act(f"use_extra_skill({'true' if force else 'false'})")
        return r or None

    def buff_layer(self, buff_id: int) -> int:
        """내 버프의 층 수 (없으면 0). 예: 881613 '허식 침식' (덴벨 보스전의 침식 수치)."""
        try:
            return int(self.act(f"buff_layer({int(buff_id)})") or 0)
        except ValueError:
            return 0

    def press_on_buff(self, buff_id: int, min_layer: int, want_btn: int = 0, ttl: float = 40.0) -> None:
        """버프 층이 min_layer 이상이 되는 프레임에 게임이 F 를 누르게 걸어 둔다 (want_btn 이면 그 버튼만).

        게임 프레임 수로 시간을 세면 프레임 속도에 따라 짧아진다 (60fps 로 쳐서 40초를 걸었는데 25초에 끝났다).
        그래서 게임 쪽 제한은 넉넉히(240fps 기준) 두고, 시간은 부르는 쪽이 재서 press_on_buff_cancel 로 끝낸다."""
        self.act(f"press_on_buff({int(buff_id)}, {int(min_layer)}, {int(want_btn)}, {int(ttl * 240)})")

    def press_on_buff_state(self) -> str:
        """press_on_buff 결과: "armed" / "done|층" / "expired|최고층" / "cancel" / ""."""
        return self.act("press_on_buff_state()") or ""

    def press_on_buff_cancel(self) -> None:
        self.act("press_on_buff_cancel()")

    def normal_attack(self, hold_frames: int = 4) -> None:
        """일반 공격(슬롯 1)을 누르고 hold_frames 뒤 뗀다 (공중 낙하 공격 등, 키/마우스 입력 없음)."""
        self.act(f"normal_attack({int(hold_frames)})")

    def box_text(self, label: str) -> Tuple[Optional[str], str]:
        """(what stands in the text box next to this label in our panel, ""), or (None, why it was not found)."""
        reply = self.act("box_text(" + json.dumps(label, ensure_ascii=False) + ")") or ""
        kind, _, text = reply.partition("|")
        return (text, "") if kind == "ok" else (None, text or "no answer")

    def actor_state(self) -> Optional[int]:
        """내 캐릭터의 상태 번호 (EActorState: 0 보통, 3 점프, 14 낙하, 16 부유(Flow), 17 활공 ...). 못 읽으면 None."""
        r = self.lua("local s = '' pcall(function() s = tostring(Z.EntityMgr.PlayerEnt:GetLuaLocalAttrState()) end) "
                     "return s")
        try:
            return int(r)
        except (TypeError, ValueError):
            return None

    def dungeon_vars(self) -> dict:
        """지금 던전의 변수들 {이름: 값} (퀘스트 진행도 같은 것). 던전 밖이거나 못 읽으면 빈 dict.

        게임 자신의 읽기(dungeon_var VM 의 GetDungeonVarValue: ipairs 로 돌며 이름이 처음 맞는 것)와 똑같이 읽는다.
        예전에는 pairs 로 돌며 같은 이름이 여럿이면 마지막 것을 썼다."""
        code = (
            "local out = {} "
            "pcall(function() "
            "  local list = Z.ContainerMgr.DungeonSyncData.dungeonVar.dungeonVarData "
            "  local seen = {} "
            "  for _, it in ipairs(list) do "
            "    local d = it.__data__ or it "
            "    if not seen[d.name] then seen[d.name] = true "
            "      out[#out + 1] = tostring(d.name) .. '=' .. tostring(d.value) end "
            "  end "
            "end) "
            "return table.concat(out, ';')")
        out = {}
        for item in (self.lua(code) or "").split(";"):
            name, _, value = item.partition("=")
            try:
                out[name] = int(float(value))
            except ValueError:
                pass
        return out

    def dungeon_vars_raw(self) -> str:
        """진단용: 던전 변수 목록 그대로 (순서·중복 포함) + 게임 자신의 읽기 값 + 파티원별 개인 변수."""
        return self.lua(
            "local out = {} "
            "pcall(function() "
            "  local l = Z.ContainerMgr.DungeonSyncData.dungeonVar.dungeonVarData "
            "  out[#out + 1] = 'n=' .. tostring(#l) "
            "  for i, it in ipairs(l) do out[#out + 1] = i .. ':' .. tostring(it.name) .. '=' .. tostring(it.value) end "
            "end) "
            "pcall(function() "
            "  local vm = Z.VMMgr.GetVM('dungeon_var') "
            "  out[#out + 1] = 'game=' .. tostring(vm.GetDungeonVarValueByType(1, 'affix_value')) "
            "    .. '/' .. tostring(vm.GetDungeonVarValueByType(1, 'affix_value_max')) "
            "    .. ' personal=' .. tostring(vm.GetDungeonVarValueByType(2, 'affix_value')) "
            "end) "
            # 파티원마다 따로 가진 개인 변수 (게임: dungeonVarAll.dungeonVarAllMap[charId].dungeonVarData).
            # 솔로면 비어 있다. 내 것은 me 로 표시한다.
            "pcall(function() "
            "  local me = Z.ContainerMgr.CharSerialize.charId "
            "  local m = Z.ContainerMgr.DungeonSyncData.dungeonVarAll.dungeonVarAllMap "
            "  local n = 0 "
            "  for cid, it in pairs(m.__data__ or m) do "
            "    n = n + 1 "
            "    local vs = {} "
            "    pcall(function() for _, d in ipairs(it.dungeonVarData) do vs[#vs + 1] = tostring(d.name) .. '=' .. tostring(d.value) end end) "
            "    out[#out + 1] = (cid == me and 'me' or 'member') .. '(' .. tostring(cid) .. ')[' .. table.concat(vs, ',') .. ']' "
            "  end "
            "  out[#out + 1] = 'members=' .. n "
            "end) "
            "return table.concat(out, ' ')") or ""

    def flight_state(self) -> Tuple[str, float, int]:
        """마지막 점프의 결과: ("air"|"landed"|"lost"|"", 뛴 자리에서 착지까지 거리, 2단 점프 횟수)."""
        parts = (self.act("flight_state()") or "").split("|")
        try:
            return parts[0], float(parts[1]) if len(parts) > 1 else 0.0, int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            return parts[0], 0.0, 0

    def jump_trace(self) -> List[str]:
        """최근 점프(최대 12개)의 진단 기록 - 한 줄에 한 점프 ('누르기 전 | 누른 뒤' 프레임들)."""
        return [l for l in (self.act("jump_trace()") or "").split("\n") if l.strip()]

    def jump_try_state(self) -> Tuple[int, bool, int]:
        """마지막 jump_at 의 (누른 횟수, 떴는가, 처음 누를 때 상태). 아직 없으면 (0, False, -1)."""
        parts = (self.act("jump_try_state()") or "").split("|")
        try:
            return int(parts[0]), parts[1] == "1", int(parts[2])
        except (ValueError, IndexError):
            return 0, False, -1

    def jump_at_state(self) -> str:
        """걸어 둔 점프: "armed" / "done" / "expired" / "cancel" / "" (걸어 둔 적 없음)."""
        return (self.act("jump_at_state()") or "").split("|")[0]

    def jump_at_cancel(self) -> None:
        try:
            self.act("jump_at_cancel()")
        except (BridgeError, LuaError):
            pass

    def release_actions(self) -> None:
        """봇이 끝날 때: 자동전투를 붙잡아두던 것을 푼다 (상태는 그대로 둔다)."""
        try:
            self.act("release()")
        except (BridgeError, LuaError):
            pass

    def dessert_state(self) -> Tuple[int, bool]:
        """슈퍼 에너지 디저트: (가방에 있는 개수, 효과가 켜져 있는가). 개수를 못 읽으면 -1."""
        text = self.act("dessert_state()") or ""
        count, _, on = text.partition("|")
        try:
            return _to_int(count), on == "1"
        except ValueError:
            raise LuaError(f"디저트 상태를 읽지 못했습니다: {text!r}")

    # My class: id, role (game table "Talent": 1 dps / 2 heal / 3 tank), class name, spec number, spec name.
    # Checked in game 12-22 (run_my_class.lua / run_class_table.lua). Also every class's name and role.
    _CLASS_LUA = (
        "local o = {} "
        "local function C(v) if type(v) == 'string' then return v end "
        "local ok, x = pcall(function() return v:ToString() end) return ok and x or tostring(v) end "
        "local t = Z.TableMgr.GetTable('ProfessionSystemTableMgr') "
        "local pid = Z.VMMgr.GetVM('profession'):GetCurProfession() "
        "local role, name = 0, '' "
        "pcall(function() local r = t.GetRow(pid, true) role = r.Talent name = C(r.Name) end) "
        "local tv = Z.VMMgr.GetVM('talent_skill') "
        "local st, sn = 0, '' "
        "pcall(function() st = tv.GetProfressionTalentStage(pid) end) "
        "pcall(function() sn = C(tv.GetCurProfessionTalentStageName(pid)) end) "
        "o[1] = table.concat({tostring(pid), tostring(role), name, tostring(st), sn}, '\\t') "
        "for id = 1, 20 do pcall(function() local r = t.GetRow(id, true) "
        "if r then o[#o + 1] = table.concat({tostring(id), tostring(r.Talent), C(r.Name)}, '\\t') end end) end "
        "return table.concat(o, '\\n')"
    )

    def my_class(self) -> Optional[dict]:
        """{"cls_id", "role", "cls", "spec_id", "spec", "names": {id: (name, role)}}. 못 읽으면 None."""
        text = self.lua(self._CLASS_LUA) or ""
        lines = text.split("\n")
        try:
            pid, role, name, st, sn = (lines[0].split("\t") + [""] * 5)[:5]
            out = {"cls_id": int(pid), "role": int(role or 0), "cls": name,
                   "spec_id": int(float(st or 0)), "spec": sn, "names": {}}
        except (ValueError, IndexError):
            return None
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) == 3:
                try:
                    out["names"][int(parts[0])] = (parts[2], int(parts[1] or 0))
                except ValueError:
                    pass
        return out if out["cls_id"] > 0 else None

    def bag_equips(self) -> dict:
        """Equipment in the bag: {uuid: {"part", "best", "main", "sub", "name"}} (see bag_equips in actions.lua)."""
        out = {}
        for line in (self.act("bag_equips()") or "").split("\n"):
            p = line.split("|", 5)
            if len(p) == 6:
                out[p[0]] = {"part": _to_int(p[1]), "best": p[2].startswith("1"),
                             "main": _to_int(p[3]), "sub": _to_int(p[4]), "name": p[5]}
        return out

    def dungeon_loot(self, dungeon_id: int, master: int = 0) -> tuple:
        """(class id, [(part, best, main, sub), ...]): equipment a clear can give to the current class."""
        lines = (self.act(f"dungeon_loot({int(dungeon_id)}, {int(master)})") or "").split("\n")
        rows = []
        for line in lines[1:]:
            p = line.split("|")
            if len(p) == 4:
                rows.append((_to_int(p[0]), p[1].startswith("1"), _to_int(p[2]), _to_int(p[3])))
        return (_to_int(lines[0]) if lines[0] else 0), sorted(rows)

    def item_count(self, config_id: int) -> int:
        """가방에 있는 아이템(화폐 포함) 개수. 못 읽으면 -1."""
        try:
            return _to_int(self.act(f"item_count({int(config_id)})") or "-1")
        except ValueError:
            return -1

    def season_shop_fetch(self) -> bool:
        """시즌 상점 목록을 서버에서 받아 두게 한다. 읽기는 season_shop_list."""
        return self.act("season_shop_fetch()") == "started"

    def season_shop_list(self, currency: int) -> Optional[List[dict]]:
        """받아 둔 시즌 상점에서 이 화폐로 사는 상품들. 아직 안 받았으면 None.

        각 항목: mall(상품 번호), cost, kind(제한 종류 - 4 = 주간), can(더 살 수 있는 개수, -1 = 제한 없음), name
        """
        text = self.act(f"season_shop_list({int(currency)})") or ""
        if text == "wait":
            return None
        if text.startswith("ERR"):
            raise LuaError(text)
        out = []
        for line in text.split(";"):
            parts = line.split("|", 4)
            if len(parts) != 5:
                continue
            try:
                out.append({"mall": _to_int(parts[0]), "cost": _to_int(parts[1]), "kind": _to_int(parts[2]),
                            "can": _to_int(parts[3]), "name": parts[4]})
            except ValueError:
                continue
        return out

    def shop_buy(self, mall_id: int, num: int) -> bool:
        """시즌 상점에서 산다 (요청만). 샀는지는 item_count 로 확인."""
        return self.act(f"shop_buy({int(mall_id)}, {int(num)})") == "started"

    def dessert_use(self) -> bool:
        """슈퍼 에너지 디저트를 하나 먹는다. 요청만 한다 - 먹혔는지는 dessert_state 로 확인."""
        return self.act("dessert_use()") == "started"

    def boss_dbm(self) -> Dict[str, int]:
        """보스바 아래 '다음 패턴' 예고 중 지금 보이는 것 {이름: 남은 초}. 보스바가 없으면 {}."""
        res: Dict[str, int] = {}
        for item in (self.act("boss_dbm()") or "").split(";"):
            name, _, secs = item.rpartition("=")
            if name:
                try:
                    res[name] = int(secs)
                except ValueError:
                    res[name] = -1
        return res

    def boss_cd(self) -> Tuple[int, List[dict]]:
        """보스의 즉사 패턴 예고. (서버 시각 ms, 항목 목록).

        게임이 보스 옆에 '패턴 이름 + 남은 시간'으로 보여주는 것의 원본이다. 항목은
        {"path": .., "beginTime": .., "duration": .., "validCDTime": .., ...} 이고
        숫자로 읽히는 값은 숫자로 바꿔준다. 예고가 없으면 빈 목록.
        """
        return parse_boss_cd(self.act("boss_cd()") or "")

    def boss_events(self) -> List[str]:
        """지난번 호출 뒤로 게임이 낸 보스 스킬 이벤트들 ("서버시각,이름,값,..." 꼴)."""
        text = self.act("boss_events()") or ""
        return [e for e in text.split(";") if e]

    def skip(self) -> str:
        """스킵할 수 있는 컷신/대화가 떠 있으면 스킵한다. 스킵한 화면 이름, 없으면 ""."""
        return self.act("skip()") or ""

    def move(self, x: float, z: float, scale: float = 1.0,
             radius: float = 0.3, ttl: float = 0.8) -> dict:
        """(x, z)로 걷게 한다. radius 안에 들면 플러그인이 알아서 멈춘다.

        ttl 초 안에 다시 부르지 않으면 멈춘다. 반환값은 현재 상태다.

        반환값의 'arrived'는 여기서 좌표로 다시 계산한다. 플러그인이 주는 값은
        '직전 프레임에, 직전 명령 기준으로' 계산된 것이라 믿으면 안 된다 — 한 지점에
        도착한 직후 다른 지점으로 가라고 하면, 아직 프레임이 안 넘어가서 앞 명령의
        arrived=True 가 그대로 돌아온다 (그래서 출발도 안 하고 도착했다고 판정했다).
        좌표는 어느 명령 기준인지와 무관하므로 이쪽이 맞다.
        """
        state = self._get("/move", x=f"{x:.3f}", z=f"{z:.3f}", scale=f"{scale:.2f}",
                          radius=f"{radius:.2f}", ttl=f"{ttl:.2f}")
        if state.get("has_pos"):
            here = Vec2(float(state["x"]), float(state["z"]))
            state["dist"] = (Vec2(x, z) - here).length
            state["arrived"] = state["dist"] <= radius
        else:
            state["arrived"] = False
        return state

    def stick(self, x: float, y: float, ttl: float = 0.6) -> bool:
        """카메라 기준 스틱 값을 그대로 넣는다 (플러그인 0.7.0~). 키보드 W 는 (0, 1).

        /move 는 '좌표 쪽으로'를 카메라 기준 스틱으로 바꿔 넣는데, 활강 중 수직 낙하는 W 그대로가 필요했다
        (2026-12-01 146번: /move 로 밀었더니 그냥 활강 속도). 플러그인이 모르는 요청이면 False."""
        try:
            self._get("/stick", x=f"{x:.3f}", y=f"{y:.3f}", ttl=f"{ttl:.2f}")
            return True
        except BridgeError as e:
            if "unknown path" in str(e):
                return False
            raise

    def trace(self, on: Optional[bool] = None) -> dict:
        """입력 추적 (플러그인 0.7.0~, 진단용): on=True 켜기, False 끄기, None 이면 쌓인 호출만 가져온다."""
        if on is None:
            return self._get("/trace")
        return self._get("/trace", on="1" if on else "0")

    def stop(self) -> None:
        """스틱을 놓는다. 실패해도 예외를 던지지 않는다 — ttl이 어차피 멈춘다."""
        try:
            self._get("/stop")
        except BridgeError:
            pass

    # --- 사용 가능 여부 ----------------------------------------------------

    def probe(self) -> Tuple[bool, str]:
        """지금 쓸 수 있는지 확인한다. (가능 여부, 사람이 읽을 이유)."""
        try:
            self._get("/ping")
            # 아무도 안 부르는 동안 플러그인은 상태를 갱신하지 않는다. 첫 호출은
            # '깨우는' 용도고, 한 프레임 뒤의 값이 진짜다.
            self._get("/state")
            time.sleep(0.15)
            s = self._get("/state")
        except BridgeError as e:
            return False, str(e)

        if not s.get("ready"):
            return False, "플러그인이 아직 상태를 못 읽었습니다"
        if not s.get("in_world"):
            return False, f"게임이 월드 상태가 아닙니다 (phase={s.get('phase')})"
        if not s.get("has_pos"):
            return False, "플러그인이 캐릭터 위치를 못 읽습니다"
        if s.get("age_ms", 0) > 1000:
            return False, f"플러그인 상태가 갱신되지 않습니다 ({s.get('age_ms')}ms 전 값)"
        return True, "사용 가능"


# --- 여러 클라이언트 ---------------------------------------------------------

def discover(timeout: float = 0.6) -> List[dict]:
    """떠 있는 브리지를 전부 찾는다. [{port, pid, version, url}, ...] (포트 순).

    게임 클라이언트마다 플러그인이 8990부터 빈 포트를 하나씩 잡는다. 클라이언트를
    여러 개 띄우면 어느 포트가 어느 게임인지는 pid로 구분한다.

    포트를 하나씩 차례로 두드리면 안 열린 포트마다 연결 제한 시간만큼 걸린다.
    그래서 한꺼번에 두드린다.
    """
    def probe(port: int) -> Optional[dict]:
        url = f"{HOST}:{port}"
        try:
            info = MoveBridge(url, timeout=timeout).ping()
        except BridgeError:
            return None
        # 구버전(0.1)은 port/pid 를 안 준다. 포트는 우리가 아는 값으로 채운다.
        return {"port": port, "pid": info.get("pid"), "version": info.get("version", "?"),
                "url": url}

    with ThreadPoolExecutor(max_workers=PORT_COUNT) as pool:
        found = pool.map(probe, range(FIRST_PORT, FIRST_PORT + PORT_COUNT))
    return [f for f in found if f]


def find_for_pid(pid: Optional[int]) -> Optional[MoveBridge]:
    """이 게임 프로세스(pid)에 붙은 브리지. 못 찾으면 None.

    봇은 키 입력과 화면 캡처를 '게임 창 하나'에 대고 한다. 이동 명령도 반드시
    같은 클라이언트로 가야 한다 — 다른 클라이언트의 브리지를 잡으면 화면은
    A를 보면서 B의 캐릭터를 걷게 한다.

    pid를 모르거나(None) 플러그인이 구버전이라 pid를 안 알려주면, 떠 있는 게
    하나뿐일 때만 그걸 쓴다. 둘 이상이면 고를 근거가 없으므로 쓰지 않는다.
    """
    found = discover()
    if not found:
        return None
    if pid is not None:
        for f in found:
            if f["pid"] == pid:
                return MoveBridge(f["url"])
    unknown = [f for f in found if f["pid"] is None] if pid is not None else found
    if len(found) == 1 and len(unknown) == 1:
        return MoveBridge(unknown[0]["url"])
    return None


# --- 키 입력 없이 '조작 가능'을 확인하기 -------------------------------------

def wait_until_walking(bridge: MoveBridge, target: Vec2, timeout: float = 30.0,
                       min_move: float = 0.3, log=print,
                       should_stop=lambda: False) -> bool:
    """target 쪽으로 걷게 하면서, 실제로 움직이기 시작할 때까지 기다린다.

    로딩, 컷신, 시작 카운트다운 동안에는 이동이 먹지 않는다. 그게 풀렸는지 알려면
    움직여보는 수밖에 없는데, 예전에는 W 키를 눌러서 확인했다. 그러면 창이 앞에
    있어야 하고, 워프 직후처럼 어디를 보고 있는지 모를 때 엉뚱한 쪽으로 걸어간다.

    여기서는 어차피 가야 할 곳(target)으로 걷기 명령을 보낸다. 움직이기 시작하면
    그대로 걸어가면 되므로 헛걸음이 없다. 키는 누르지 않는다.

    움직이기 시작했으면(또는 이미 목표 위면) True. 시간 안에 안 되면 False.
    브리지에 문제가 생기면 BridgeError 가 그대로 올라간다.
    """
    deadline = time.time() + timeout
    start: Optional[Vec2] = None
    waited = 0
    while time.time() < deadline:
        if should_stop():
            bridge.stop()
            return False
        state = bridge.move(target.x, target.z, radius=0.3, ttl=0.6)
        if state.get("arrived"):
            return True
        if not state.get("has_pos") or state.get("ui_loading"):
            start = None                    # 로딩 중의 좌표는 기준으로 쓰지 않는다
        else:
            here = Vec2(float(state["x"]), float(state["z"]))
            if start is None:
                start = here
            elif (here - start).length >= min_move:
                log("[대기] 조작 가능 확인 (키 입력 없음)")
                return True
        waited += 1
        if waited % 12 == 0:
            log(f"[대기] 아직 움직이지 않습니다... ({int(deadline - time.time())}초 남음)")
        time.sleep(0.25)
    bridge.stop()
    log("[대기] 시간 안에 움직이지 못했습니다.")
    return False
