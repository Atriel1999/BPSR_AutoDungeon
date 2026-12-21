"""파티장 봇이 파티원 봇에게 보내는 신호: "이 판은 오토던전으로 돌린다".

파티원은 파티장이 무엇을 어떻게 시작했는지 알 방법이 없다. 그래서 예전에는 따라 들어간
던전에 웨이포인트가 있으면 무조건 돌았는데, 파티장이 손으로 들어간 판(다른 난이도, 그냥
같이 노는 판)에서도 혼자 뛰어다니게 된다.

그래서 파티장 봇이 도는 동안 파티 설명(파티 정보와 파티 찾기에 나오는 글)에 짧은 표시를
달아 둔다. 파티 설명은 게임이 파티원 모두에게 알려주는 값이라 다른 PC, 다른 집에서도 읽힌다.

    #AD<던전 번호>.<마스터 단계>        예: "#AD6565.6"   (마스터가 아니면 단계는 0)

원래 적혀 있던 설명은 그대로 두고 끝에 붙이며, 봇이 끝나면 떼어낸다. 파티원 봇은 지금 들어온
던전의 번호가 표시와 같을 때만 돈다.
"""

import re
from typing import Optional, Tuple

_TAG = re.compile(r"\s*#AD(\d+)\.(\d+)")


def read(desc: Optional[str]) -> Optional[Tuple[int, int]]:
    """설명에 달린 표시. (던전 번호, 마스터 단계), 없으면 None."""
    m = _TAG.search(desc or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def strip(desc: Optional[str]) -> str:
    """표시를 떼어낸 원래 설명."""
    return _TAG.sub("", desc or "").rstrip()


def tagged(desc: Optional[str], dungeon_id: int, master_level: int = 0) -> str:
    """원래 설명에 표시를 단 것 (이미 달려 있던 표시는 바꿔 단다)."""
    base = strip(desc)
    tag = f"#AD{int(dungeon_id)}.{max(0, int(master_level or 0))}"
    return f"{base} {tag}" if base else tag
