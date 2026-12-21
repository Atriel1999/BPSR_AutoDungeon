"""웨이포인트 녹화 (게임 안 패널에서 쓰는 것).

예전에는 record_waypoints.py 를 따로 띄워놓고 걸으면서 Numpad+ 를 눌러 한 점씩
찍었다. 여기서는 걸으면 알아서 찍힌다: 마지막으로 찍은 점에서 일정 거리 이상
멀어지면 새 점을 찍는다. 저장 형식은 같아서 기존 파일과 섞어 쓸 수 있다.

기존 형식에 없던 것 두 가지를 점에 붙일 수 있다 (없어도 되는 선택 항목이다):
    "action": "f"   이 지점에서 F를 누른다
    "warp": true    그 F로 다른 곳으로 순간이동한다
예전에는 이걸 dungeons.py 에 번호로 적어야 했다 (waypoint_actions, warp_waypoints).
경로를 다시 녹화하면 번호가 전부 바뀌니 파일에 같이 두는 편이 안전하다.

워프는 알아서 잡는다. 한 번 조회하는 사이(0.2초)에 좌표가 30 넘게 튀면 걸어서 갈
수 없는 거리이므로 순간이동이다. 튀기 직전 위치를 'F 워프 지점'으로 찍는다.
워프하지 않는 F(문, 장치)는 그 자리에서 'F 지점 추가'를 눌러야 한다.
"""

import json
import os
import time
from datetime import datetime
from typing import List, Optional, Tuple

from .api import Position

WARP_MIN_DIST = 30.0        # 이만큼 한 번에 튀면 워프 (follower 의 warp_min_dist 와 같은 기준)
MIN_SPACING, MAX_SPACING = 1.5, 8.0


def _dist(a: dict, b) -> float:
    """찍어둔 점 a 와 위치 b 의 수평 거리 (높이는 보지 않는다 - 주행도 그렇다)."""
    return ((a["x"] - b.x) ** 2 + (a["z"] - b.z) ** 2) ** 0.5


class Recorder:
    def __init__(self, waypoint_dir: str = "waypoints"):
        self.waypoint_dir = waypoint_dir
        self.active = False
        self.file_id = ""
        self.difficulty = ""
        self.auto = True            # 자동 좌표 찍기 (걸으면 알아서 찍는다). 끄면 '좌표 찍기' 버튼으로만 찍는다
        self.spacing = 3.0          # 그때의 점 간격
        self.points: List[dict] = []
        self._prev: Optional[Position] = None   # 직전에 본 위치 (워프 감지용)
        self.hold_jumps = False     # '봇 불러오기' 하는 동안 점프·부유 감지를 점으로 찍지 않는다

    # --- 시작/끝 ------------------------------------------------------------

    def path(self, file_id: Optional[str] = None, difficulty: Optional[str] = None) -> str:
        return os.path.join(self.waypoint_dir,
                            f"{file_id or self.file_id}_{difficulty or self.difficulty}.json")

    def existing_count(self, file_id: str, difficulty: str) -> int:
        """이미 녹화된 파일의 점 개수. 없으면 0."""
        try:
            with open(self.path(file_id, difficulty), encoding="utf-8") as f:
                return len(json.load(f).get("positions", []))
        except (OSError, ValueError):
            return 0

    def start(self, file_id: str, difficulty: str) -> str:
        self.active = True
        self.file_id, self.difficulty = file_id, difficulty
        self.points = []
        self._prev = None
        return f"[녹화] 시작: {file_id} / {difficulty}"

    def cancel(self) -> str:
        n = len(self.points)
        self.active = False
        self.points = []
        self._prev = None
        return f"[녹화] 취소했습니다 (찍어둔 {n}개는 버렸습니다)"

    # --- 점 찍기 ------------------------------------------------------------

    def _append(self, pos: Position, action: str = "", warp: bool = False) -> dict:
        p = {"timestamp": time.time(), "waypoint_number": len(self.points) + 1,
             "x": round(pos.x, 3), "y": round(pos.y, 3), "z": round(pos.z, 3), "map": "Unknown"}
        if action:
            p["action"] = action
        if warp:
            p["warp"] = True
        self.points.append(p)
        return p

    def add(self, pos: Optional[Position], action: str = "") -> str:
        """지금 위치를 찍는다. action 을 주면 그 지점에서 누를 키로 적는다.

        방금 찍은 점 바로 위에서 'F 지점 추가'를 누르면 점을 또 찍지 않고 그 점에 F만
        붙인다 (자동으로 찍힌 직후에 누르는 일이 많다).
        """
        if not self.active:
            return "[녹화] 녹화 중이 아닙니다"
        if pos is None:
            return "[녹화] 지금 위치를 읽지 못했습니다"
        if action and self.points and _dist(self.points[-1], pos) < 0.5:
            self.points[-1]["action"] = action
            return f"[녹화] {len(self.points)}번에 {action.upper()} 표시"
        p = self._append(pos, action)
        tag = f" ({action.upper()})" if action else ""
        return f"[녹화] {p['waypoint_number']}번{tag}  x={p['x']:.1f} z={p['z']:.1f}"

    def add_callbots(self, pos: Optional[Position], since: float) -> str:
        """'봇 불러오기'를 한 자리를 찍는다 (action "callbots": 주행 때 그 자리에서 2단 점프 -> 부유 -> 내려옴).

        봇 불러오기 동안 점프·부유 감지가 그 자리를 '점프 지점'/'부유 지점'으로 찍었을 수 있다 - since 뒤에 찍힌
        그런 표시는 지운다 (점프 감지는 hold_jumps 로 막아 두지만, 막기 전에 들어온 것까지).
        """
        if not self.active:
            return "[녹화] 녹화 중이 아닙니다"
        if pos is None:
            return "[녹화] 지금 위치를 읽지 못했습니다"
        for p in self.points:
            if p.get("timestamp", 0) >= since - 0.5 and p.get("action") in ("jump", "flow") and _dist(p, pos) < 18.0:
                p.pop("action", None)
        last = self.points[-1] if self.points else None
        if last is not None and _dist(last, pos) < 0.5 and not last.get("action"):
            last["action"] = "callbots"
            n = last["waypoint_number"]
        else:
            n = self._append(pos, "callbots")["waypoint_number"]
        calls = sum(1 for p in self.points if p.get("action") == "callbots")
        return f"[녹화] {n}번을 '봇 불러오기' 지점으로 찍었습니다 (봇 불러오기 {calls}개)"

    def add_jump(self, pos: Optional[Position]) -> Optional[str]:
        """점프한 자리를 '점프 지점'으로 찍는다 (게임이 알려준 도약 순간의 위치).

        방금 찍은 점이 바로 그 자리이고 할 일이 없으면 그 점에 점프만 붙인다. F 같은 다른 할 일이
        붙은 점이면 덮어쓰지 않고 새 점을 찍는다.
        """
        if not self.active or pos is None or self.hold_jumps:
            return None
        last = self.points[-1] if self.points else None
        if last is not None and _dist(last, pos) < 0.5 and not last.get("action"):
            last["action"] = "jump"
            n = last["waypoint_number"]
        else:
            n = self._append(pos, "jump")["waypoint_number"]
        jumps = sum(1 for p in self.points if p.get("action") == "jump")
        return f"[녹화] {n}번을 점프 지점으로 찍었습니다 (점프 {jumps}개)"

    def add_flow(self, pos: Optional[Position]) -> Optional[str]:
        """부유(2단 점프 후 Q) 시작을 감지했을 때, 직전 도약 지점을 '부유 지점'으로 바꾼다.

        도약 지점(1단 점프)에서 2단 점프 -> Q 순서로 실행해야 하므로, 공중 좌표가 아니라
        직전 5초·18m 이내의 첫 점프 지점을 'flow' 로 올리고 그 사이의 공중 2단 점프 표시는 지운다.
        """
        if not self.active or pos is None or self.hold_jumps:
            return None
        now = time.time()
        jump_indices = []
        for idx in range(len(self.points) - 1, max(-1, len(self.points) - 8), -1):
            p = self.points[idx]
            if now - p.get("timestamp", 0) > 5.0 or _dist(p, pos) > 18.0:
                break
            if p.get("action") == "jump":
                jump_indices.append(idx)
        if jump_indices:
            takeoff_idx = jump_indices[-1]      # 가장 먼저 뛴(땅에서 도약한) 지점
            self.points[takeoff_idx]["action"] = "flow"
            for mid in jump_indices[:-1]:
                self.points[mid].pop("action", None)
            n = self.points[takeoff_idx]["waypoint_number"]
        else:
            last = self.points[-1] if self.points else None
            if last is not None and _dist(last, pos) < 0.5 and not last.get("action"):
                last["action"] = "flow"
                n = last["waypoint_number"]
            else:
                n = self._append(pos, "flow")["waypoint_number"]
        flows = sum(1 for p in self.points if p.get("action") == "flow")
        return f"[녹화] {n}번을 부유 지점으로 찍었습니다 (2단 점프->Q, 부유 {flows}개)"

    def undo(self) -> str:
        if not self.points:
            return "[녹화] 지울 점이 없습니다"
        p = self.points.pop()
        return f"[녹화] {p['waypoint_number']}번을 지웠습니다 (남은 {len(self.points)}개)"

    def feed(self, pos: Optional[Position]) -> Optional[str]:
        """주기적으로 지금 위치를 알려준다. 점을 찍었으면 로그에 남길 말을 돌려준다."""
        if not self.active or pos is None:
            return None
        prev, self._prev = self._prev, pos

        # 순간이동: 직전 위치에서 한 번에 너무 멀리 왔다. 튀기 직전 자리가 F를 누른 곳이다.
        if prev is not None and ((prev.x - pos.x) ** 2 + (prev.z - pos.z) ** 2) ** 0.5 >= WARP_MIN_DIST:
            if self.points and _dist(self.points[-1], prev) < 0.5:
                gate = self.points[-1]
                gate["action"] = gate.get("action") or "f"
                gate["warp"] = True
            else:
                gate = self._append(prev, "f", True)
            landed = self._append(pos)
            return (f"[녹화] 워프 감지 - {gate['waypoint_number']}번을 F 워프 지점으로, "
                    f"{landed['waypoint_number']}번을 도착 지점으로 찍었습니다")

        if not self.auto:
            return None
        if not self.points:
            p = self._append(pos)
            return f"[녹화] 1번 (시작 지점)  x={p['x']:.1f} z={p['z']:.1f}"
        if _dist(self.points[-1], pos) >= self.spacing:
            p = self._append(pos)
            # 로그가 점마다 한 줄씩 쌓이면 다른 내용이 밀려난다. 10개마다만 알린다.
            if p["waypoint_number"] % 10 == 0:
                return f"[녹화] {p['waypoint_number']}개째"
        return None

    def distance_from_last(self, pos: Optional[Position]) -> Optional[float]:
        if pos is None or not self.points:
            return None
        return _dist(self.points[-1], pos)

    # --- 저장 ---------------------------------------------------------------

    def save(self, recorder: str = "") -> Tuple[bool, str]:
        """파일로 저장한다. (성공 여부, 로그에 남길 말).

        같은 이름의 파일이 있으면 지우지 않고 backup 폴더로 옮긴다. 잘 돌던 경로를
        실수로 덮어써도 되돌릴 수 있어야 한다.
        """
        if not self.active:
            return False, "[녹화] 녹화 중이 아닙니다"
        if len(self.points) < 2:
            return False, f"[녹화] 점이 {len(self.points)}개뿐이라 저장하지 않았습니다"

        for i, p in enumerate(self.points, start=1):
            p["waypoint_number"] = i
        result = {
            "metadata": {
                "recorded_at": datetime.now().isoformat(),
                "total_waypoints": len(self.points),
                "recording_type": "ingame_auto" if self.auto else "ingame_manual",
                "spacing": self.spacing,
                "dungeon": self.file_id,
                "difficulty": self.difficulty,
                "local": True,           # 이 PC에서 녹화했다 (routes.py 가 '내 녹화'로 보여준다)
                "recorder": recorder,    # 녹화한 캐릭터 이름. 이 이름으로 접속했을 때만 저장소에 올릴 수 있다
            },
            "positions": self.points,
        }
        path = self.path()
        note = ""
        try:
            os.makedirs(self.waypoint_dir, exist_ok=True)
            if os.path.exists(path):
                backup_dir = os.path.join(self.waypoint_dir, "backup")
                os.makedirs(backup_dir, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup = os.path.join(backup_dir, f"{self.file_id}_{self.difficulty}.{stamp}.json")
                os.replace(path, backup)
                note = f" (기존 파일은 {backup} 로 옮겼습니다)"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2, ensure_ascii=False)
        except OSError as e:
            return False, f"[녹화] 저장하지 못했습니다: {e}"

        actions = sum(1 for p in self.points
                      if p.get("action") and p.get("action") not in ("jump", "flow", "callbots"))
        warps = sum(1 for p in self.points if p.get("warp"))
        jumps = sum(1 for p in self.points if p.get("action") == "jump")
        flows = sum(1 for p in self.points if p.get("action") == "flow")
        calls = sum(1 for p in self.points if p.get("action") == "callbots")
        n = len(self.points)
        self.active = False
        self.points = []
        self._prev = None
        flow_note = f", 부유 {flows}개" if flows else ""
        call_note = f", 봇 불러오기 {calls}개" if calls else ""
        return True, (f"[녹화] 저장했습니다: {path} - 점 {n}개, F 지점 {actions}개"
                      f"(그중 워프 {warps}개), 점프 {jumps}개{flow_note}{call_note}{note}")
