"""보스방에서 교전이 시작되는 지점 기억하기.

몇몇 던전은 보스방에 들어간 뒤 앞으로 더 걸어가야 보스가 깨어난다. 원래는
"W를 N초 누른다"로 해결했다 (dungeons.py 의 boss_approach_sec). 키를 누르는
방식이라 게임 창이 앞에 있어야 한다.

W를 한 번 눌러보면 어디까지 가는지 알 수 있다. 그 도착 좌표를 적어두면 다음부터는
키 없이 그 좌표로 걸어가면 된다. 그래서 dungeon_ids 와 같은 방식으로 겪으면서 배운다:
처음 한 번은 W로 가고, 그때 도착한 곳을 기억한다.
"""

import json
import os
from typing import Optional, Tuple

PATH = os.path.join(os.path.dirname(__file__), "boss_points.json")


def _key(file_id: str, difficulty: str) -> str:
    return f"{file_id}_{difficulty}"


def _load() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get(file_id: str, difficulty: str) -> Optional[Tuple[float, float]]:
    """기억해 둔 교전 시작 지점 (x, z). 없으면 None."""
    value = _load().get(_key(file_id, difficulty))
    try:
        x, z = value
        return float(x), float(z)
    except (TypeError, ValueError):
        return None


def learn(file_id: str, difficulty: str, x: float, z: float) -> bool:
    """도착한 지점을 적어둔다. 새로 적었으면 True.

    이미 적힌 값은 건드리지 않는다. W 전진은 컷신에 앞부분이 씹히면 덜 가기 때문에
    매번 값이 조금씩 다르다. 처음 잘 된 값을 계속 쓰는 편이 안정적이다.
    (값이 마음에 안 들면 boss_points.json 에서 그 줄을 지우면 다시 배운다.)
    """
    data = _load()
    key = _key(file_id, difficulty)
    if key in data:
        return False
    data[key] = [round(float(x), 2), round(float(z), 2)]
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
    return True
