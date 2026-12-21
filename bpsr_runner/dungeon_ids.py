"""던전 id 기억하기.

게임에 직접 입장을 요청하려면(클릭 없이) 던전 id가 필요하다. 이 id는 던전과
난이도마다 다르고, 던전 안에 들어갔을 때의 scene 번호와 같다 (침식·티나 노멀 = 1631).

미리 다 알아둘 방법이 없어서 겪으면서 배운다. 클릭으로 한 번 들어가면 그때의
scene 번호를 적어두고, 다음부터는 그 번호로 바로 입장을 요청한다.
"""

import json
import os
from typing import Optional

PATH = os.path.join(os.path.dirname(__file__), "dungeon_ids.json")

# 던전 밖(마을과 필드 맵)의 scene 번호. 던전 id로 착각해서 적으면 안 되고, '던전에 들어왔다'로
# 보면 안 된다. 아스텔리즈(8)만 적어 두었더니 필드(유성도 11 등)에서 시작하면 던전 안으로 잘못 봤다.
# 게임 표 SceneTableMgr 에서 SceneType 이 1(열린 세계)인 것 전부 (2026-11-19 기준).
TOWN_SCENE_IDS = (
    "8",                                    # 아스텔리즈
    "7", "9", "10", "11",                   # 아스테리아 평원, 바하마르 고원, 몽테놀 계곡, 유성도
    "71", "72", "73", "74", "75", "76",
    "91", "92", "93", "94", "95",
    "101", "102", "103", "5002",
)


def _key(file_id: str, difficulty: str) -> str:
    return f"{file_id}_{difficulty}"


def _load() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get(file_id: str, difficulty: str) -> Optional[int]:
    value = _load().get(_key(file_id, difficulty))
    return int(value) if isinstance(value, int) and value > 0 else None


def find(scene) -> Optional[tuple]:
    """scene 번호가 어느 던전의 어느 난이도인지. (file_id, difficulty), 모르면 None.

    파티원은 던전을 고르지 않는다. 파티장을 따라 들어간 뒤에 '여기가 어디인지'를
    이것으로 알아낸다.
    """
    text = str(scene)
    if not text.isdigit():
        return None
    for key, value in _load().items():
        if value == int(text) and "_" in key:
            file_id, difficulty = key.rsplit("_", 1)
            return file_id, difficulty
    return None


def learn(file_id: str, difficulty: str, scene) -> bool:
    """지금 있는 scene 번호를 이 던전의 id로 적어둔다. 새로 배웠으면 True.

    마을이거나 숫자가 아니면 적지 않는다. 이미 다른 값이 적혀 있으면 덮어쓴다 —
    게임이 번호를 바꿨을 수 있고, 방금 실제로 들어온 값이 더 믿을 만하다.
    """
    text = str(scene)
    if not text.isdigit() or text in TOWN_SCENE_IDS or int(text) <= 0:
        return False
    data = _load()
    key = _key(file_id, difficulty)
    if data.get(key) == int(text):
        return False
    data[key] = int(text)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
    return True
