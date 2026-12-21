"""던전 시작 전 '서약' 고르기.

시즌 4 던전은 시작 장치 옆에 기둥 다섯 개가 서 있고, 기둥마다 상호작용이 하나씩 있다
("[속공] 서약 선택" 같은 버튼). 고른 스탯의 기둥 앞에서 F를 누르는 것과 같은 일을 한다.

기둥은 이름이 아니라 게임 표로 알아본다 (2026-11-19 거울 속의 심판에서 확인):
    장면 오브젝트(40020~40024) -> 상호작용 템플릿(1141~1145) -> 버튼 이름 "[치명타] 서약 선택" ...
그래서 다른 던전의 기둥이 번호가 달라도 버튼 이름에 '서약'이 있으면 찾는다.

고른 기둥은 그 상호작용의 조건이 거짓으로 바뀐다 (다른 기둥은 참 그대로). 그걸로 먹혔는지 확인한다.
"""

import time
from typing import Callable, List, Optional

from .bridge import BridgeError, LuaError

OATHS = ("치명타", "행운", "속공", "숙련", "만능")
NONE_LABEL = "고르지 않음"

SEARCH_RADIUS = 60.0        # 기둥을 찾는 거리 (시작 장치 근처에 모여 있다)
STAND_OFF = 1.2             # 기둥 중심에서 이만큼 떨어진 곳에 선다 (상호작용 거리 2m)

# 장면 오브젝트마다 (uuid, base id) 를 받아서, 서약 기둥이면 "uuid|스탯|템플릿|골랐나" 를 돌려준다.
_INFO_LUA = """
local so = Z.TableMgr.GetTable('SceneObjectTableMgr')
local it = Z.TableMgr.GetTable('InteractiveTableMgr')
local bt = Z.TableMgr.GetTable('InteractBtnTableMgr')
local out = {}
for _, p in ipairs({%s}) do
  pcall(function()
    local row = so.GetRow(p[2], true)
    if row == nil or row.InteractionTemplate == nil or row.InteractionTemplate[1] == nil then return end
    local tpl = row.InteractionTemplate[1][2]
    local ir = it.GetRow(tpl, true)
    local br = ir and bt.GetRow(ir.TriggerBtnId, true)
    local name = br and tostring(br.Name) or ''
    if not string.find(name, '서약', 1, true) then return end
    local stat = string.match(name, '%%[(.-)%%]') or name
    local ok = Z.InteractionMgr:CheckCondition(p[1], tpl, -1, false)
    out[#out + 1] = tostring(p[1]) .. '|' .. stat .. '|' .. tostring(tpl) .. '|' .. (ok and '0' or '1')
  end)
end
return table.concat(out, ';')
"""


def pillars(bridge) -> List[dict]:
    """근처의 서약 기둥. 항목: uuid, stat, tpl, x, z, chosen(내가 이미 고른 기둥). 없으면 빈 리스트."""
    try:
        reply = bridge.enemies(radius=SEARCH_RADIUS, dicts="EntityDict")
    except BridgeError:
        return []
    objs = {}
    for e in reply.get("enemies") or []:
        if e.get("type") != "EntSceneObject" or not e.get("has_pos"):
            continue
        try:
            uuid, base = int(e["id"]), int(e.get("base_id") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if base > 0:
            objs[uuid] = (base, float(e["x"]), float(e["z"]))
    if not objs:
        return []
    items = ",".join(f"{{{u},{b}}}" for u, (b, _, _) in objs.items())
    try:
        text = bridge.lua(_INFO_LUA % items) or ""
    except (BridgeError, LuaError):
        return []
    out = []
    for line in text.split(";"):
        parts = line.split("|")
        if len(parts) != 4:
            continue
        try:
            uuid = int(parts[0])
        except ValueError:
            continue
        _, x, z = objs.get(uuid, (0, 0.0, 0.0))
        out.append({"uuid": uuid, "stat": parts[1], "tpl": int(parts[2] or 0),
                    "x": x, "z": z, "chosen": parts[3] == "1"})
    return out


def pick(bridge, stat: str, walk_to: Callable[[float, float], bool],
         log: Callable[[str], None], stopped: Callable[[], bool] = lambda: False) -> Optional[bool]:
    """stat 기둥에서 서약을 고른다. True = 골랐다(이미 골라져 있었던 경우 포함),
    False = 못 골랐다, None = 고를 게 없다 (설정이 비어 있거나 이 던전에 기둥이 없다).

    walk_to(x, z): 그 자리로 걸어가는 함수 (러너의 _navigate_to).
    """
    if not stat or stat not in OATHS:
        return None
    found = pillars(bridge)
    if not found:
        log(f"[서약] 근처에 서약 기둥이 없습니다 - '{stat}'을 고르지 않고 시작합니다.")
        return None
    target = next((p for p in found if p["stat"] == stat), None)
    if target is None:
        names = ", ".join(p["stat"] for p in found)
        log(f"[서약] '{stat}' 기둥이 보이지 않습니다 (보이는 기둥: {names}).")
        return False
    if target["chosen"]:
        log(f"[서약] '{stat}'은 이미 골라져 있습니다.")
        return True

    def prompt_up() -> bool:
        try:
            return any(i["uuid"] == target["uuid"] for i in bridge.interactions())
        except (BridgeError, LuaError):
            return False

    if not prompt_up():
        # 기둥 한가운데로 가면 몸이 걸린다. 지금 서 있는 쪽에서 조금 떨어진 자리로 간다.
        st = {}
        try:
            st = bridge.state()
        except BridgeError:
            pass
        x, z = target["x"], target["z"]
        if st.get("has_pos"):
            dx, dz = float(st["x"]) - x, float(st["z"]) - z
            d = (dx * dx + dz * dz) ** 0.5
            if d > STAND_OFF:
                x, z = x + dx / d * STAND_OFF, z + dz / d * STAND_OFF
        log(f"[서약] '{stat}' 기둥으로 갑니다.")
        walk_to(x, z)
        if stopped():
            return False
        # 아직 프롬프트가 안 떴으면 기둥 쪽으로 조금씩 더 붙는다.
        deadline = time.time() + 4.0
        while not prompt_up() and time.time() < deadline and not stopped():
            try:
                bridge.move(target["x"], target["z"], radius=0.8, ttl=0.4)
            except BridgeError:
                break
            time.sleep(0.3)
        try:
            bridge.stop()
        except BridgeError:
            pass
        if not prompt_up():
            log(f"[서약] '{stat}' 기둥 앞에서 상호작용이 뜨지 않습니다. 고르지 않고 시작합니다.")
            return False

    try:
        bridge.interact(target["uuid"])
    except (BridgeError, LuaError) as e:
        log(f"[서약] 고르지 못했습니다: {e}")
        return False
    deadline = time.time() + 3.0
    while time.time() < deadline and not stopped():
        time.sleep(0.4)
        now = next((p for p in pillars(bridge) if p["uuid"] == target["uuid"]), None)
        if now is not None and now["chosen"]:
            log(f"[서약] '{stat}'을 골랐습니다 (키 입력 없음).")
            return True
    log(f"[서약] '{stat}'을 골랐는데 게임에 반영된 것이 보이지 않습니다.")
    return False
