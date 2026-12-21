"""좌표와 적 목록을 게임 안(브리지 플러그인)에서 읽는다.

예전에 StarResonanceAPIV5.exe(패킷 감청)가 하던 일을 게임 클라이언트에 직접 물어서 한다.
외부 프로그램이 필요 없고, 값이 늦지 않고, 클라이언트를 여러 개 띄워도 이 창의 캐릭터 것만 읽는다.

적 목록은 플러그인 0.3.0 부터 있다 (GET /enemies). 그보다 옛 플러그인이면 적 목록은 비어 있다.
"""

import time
from typing import Dict, List, Optional, Tuple

from .api import Enemy, Position
from .bridge import BridgeError, LuaError, MoveBridge
from .geometry import Vec2

# 플레이어 엔티티 id 의 아래 16비트 (Stellar EntityId.IsPlayer 와 같은 규칙).
_PLAYER_LOW16 = 640


def _is_player_id(raw) -> bool:
    try:
        return (int(raw) & 0xFFFF) == _PLAYER_LOW16
    except (TypeError, ValueError):
        return False


def usable_enemy(e: dict) -> bool:
    """플러그인이 준 엔티티 한 줄이 '싸울 상대'인가.

    플러그인은 걸러내지 않고 전부 준다 (판단을 여기 두면 게임을 다시 켜지 않고
    고칠 수 있다). 남기는 것: 살아 있고, 위치가 있고, 몬스터이고, 누군가의
    소환수가 아닌 것.
    """
    try:
        if int(e.get("hp") or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    if not e.get("has_pos"):
        return False
    if e.get("type") not in (None, "EntMonster"):
        return False
    if e.get("belong_player"):
        return False
    if e.get("summon") and _is_player_id(e.get("top_summoner")):
        return False
    return True


class GameSceneAPI:
    def __init__(self, bridge: MoveBridge):
        self.bridge = bridge
        self._last: Optional[Position] = None
        self._has_enemies: Optional[bool] = None    # 플러그인이 /enemies 를 아는가
        self.version = "?"
        # 마지막 /enemies 응답 요약 (진단용): via, total, usable, errors
        self.enemy_info: dict = {}

    # --- 좌표 ---------------------------------------------------------------

    def raw(self) -> Optional[dict]:
        """신선한 /state. 플러그인이 응답하지 않으면 None.

        아무도 안 부르는 동안 플러그인은 상태를 갱신하지 않는다. 한동안 조용하다가
        처음 부른 응답은 예전 값이므로, 그럴 때는 한 프레임 기다렸다 다시 읽는다.
        """
        try:
            s = self.bridge.state()
            for _ in range(2):
                if s.get("ready") and s.get("age_ms", 0) <= 300:
                    break
                time.sleep(0.05)
                s = self.bridge.state()
            return s
        except BridgeError:
            return None

    def position(self) -> Optional[Position]:
        """현재 좌표. 플러그인이 응답하지 않으면 None.

        로딩 화면처럼 게임이 값을 갱신하지 않는 동안에는 마지막으로 읽은 좌표를
        돌려준다 (이 값을 쓰는 쪽이 그렇게 맞춰져 있다).
        """
        s = self.raw()
        if s is None:
            return None
        if s.get("ready") and s.get("has_pos") and s.get("age_ms", 0) <= 1000:
            try:
                self._last = Position(float(s["x"]), float(s["y"]), float(s["z"]))
            except (KeyError, TypeError, ValueError):
                pass
        return self._last

    def position_or_last(self) -> Optional[Position]:
        return self.position() or self._last

    def wait_for_position(self, timeout: float = 10.0) -> Optional[Position]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            p = self.position()
            if p is not None:
                return p
            time.sleep(0.3)
        return None

    # --- 적 목록 ------------------------------------------------------------

    def has_enemies(self) -> bool:
        """플러그인이 적 목록을 줄 수 있는가 (0.3.0 이상)."""
        if self._has_enemies is None:
            try:
                self.version = str(self.bridge.ping().get("version", "?"))
                parts = tuple(int(x) for x in self.version.split(".")[:2])
                self._has_enemies = parts >= (0, 3)
            except (BridgeError, ValueError):
                return False        # 지금은 모른다. 다음에 다시 물어본다.
        return self._has_enemies

    def enemies(self) -> List[Enemy]:
        """살아있는 적 목록. 못 읽으면 빈 리스트."""
        if not self.has_enemies():
            return []
        try:
            data = self.bridge.enemies()
        except BridgeError:
            return []

        out: List[Enemy] = []
        rows = data.get("enemies") or []
        for e in rows:
            if not usable_enemy(e):
                continue
            try:
                hp = int(e["hp"])
                max_hp = int(e.get("max_hp") or 0)
                out.append(Enemy(str(e["id"]), hp, max_hp if max_hp > 0 else hp,
                                 Position(float(e["x"]), float(e["y"]), float(e["z"])),
                                 int(e.get("base_id") or 0), str(e.get("name") or "")))
            except (KeyError, TypeError, ValueError):
                continue
        self.enemy_info = {"via": data.get("via"), "total": data.get("total", len(rows)),
                           "usable": len(out), "errors": data.get("errors") or [],
                           "no_hp": sum(1 for e in rows if (e.get("max_hp") or 0) <= 0)}
        return out

    def hit_info(self, enemies: List[Enemy]) -> Dict[str, Tuple[bool, str]]:
        """적마다 (지금 맞을 수 없는가, 이름). 게임 안에서 한 번에 읽는다. 못 읽으면 빈 dict.

        '맞을 수 없음'은 게임이 그 엔티티에 켜 두는 AttrCantHit 이다 (얼음에 갇힌 보스 등).
        이름은 몬스터 표에서 (플러그인이 이름을 못 주는 경우가 있다).
        """
        if not enemies:
            return {}
        items = ",".join(f"{{{int(e.id)},{int(e.template_id or 0)}}}" for e in enemies if str(e.id).isdigit())
        if not items:
            return {}
        code = (
            "local out = {} local mt = Z.TableMgr.GetTable('MonsterTableMgr') "
            "for _, it in ipairs({" + items + "}) do "
            "  local cant, name = '0', '' "
            "  pcall(function() cant = tostring(Z.EntityMgr:GetEntity(it[1]):GetLuaAttr(Z.PbAttrEnum('AttrCantHit')).Value) end) "
            "  pcall(function() local r = mt.GetRow(it[2], true) if r then name = tostring(r.Name) end end) "
            "  out[#out + 1] = tostring(it[1]) .. '\\t' .. cant .. '\\t' .. string.gsub(name, '[\\t\\n]', ' ') "
            "end "
            "return table.concat(out, '\\n')")
        try:
            text = self.bridge.lua(code) or ""
        except (BridgeError, LuaError):
            return {}
        out: Dict[str, Tuple[bool, str]] = {}
        for line in text.split("\n"):
            parts = line.split("\t")
            if len(parts) >= 2:
                out[parts[0]] = (parts[1] not in ("0", "false", "nil", ""), parts[2] if len(parts) > 2 else "")
        return out

    def nearby_enemies(self, center: Vec2, radius: float) -> List[Enemy]:
        """중심에서 radius 안에 있는 살아있는 적. 가까운 순."""
        found = [(e, (e.pos.xz - center).length) for e in self.enemies()]
        near = [(e, d) for e, d in found if d <= radius]
        near.sort(key=lambda t: t[1])
        return [e for e, _ in near]

    # --- 확인 ---------------------------------------------------------------

    def enemy_source(self) -> str:
        """적 목록을 어디서 읽는지 (사람이 읽을 말)."""
        return "게임 내 플러그인" if self.has_enemies() else "없음"

    def check(self) -> tuple:
        """(성공여부, 사람이 읽을 메시지)."""
        s = self.raw()
        if s is None:
            return False, "게임 내 플러그인이 응답하지 않습니다."
        if not s.get("ready") or not s.get("has_pos"):
            return False, "플러그인은 응답하지만 캐릭터 위치를 못 읽습니다. 게임에 접속했는지 확인하세요."
        p = self.position()
        src = self.enemy_source()
        msg = (f"게임 내 플러그인 v{self.version} (포트 {s.get('port', '?')})에서 읽습니다. "
               f"현재 좌표 x={p.x:.2f} y={p.y:.2f} z={p.z:.2f} / 적 목록: {src}")
        if src == "없음":
            msg += "\n  → 적 목록이 없어 길목 전투를 할 수 없습니다. 플러그인을 새로 설치하세요 (게임 재시작)."
        return True, msg
