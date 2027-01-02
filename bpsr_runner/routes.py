"""웨이포인트 여러 개 고르기 + 길드 웨이포인트 공유 서버.

한 던전·난이도에 웨이포인트 파일을 여러 개 둘 수 있다. 실행 탭의 '웨이포인트'에서 고른 것으로 돈다.

    waypoints/<던전>_<난이도>.json               내가 마지막으로 녹화한 것 (녹화가 저장하는 곳)
    waypoints/backup/<던전>_<난이도>.<시각>.json  그 전에 녹화했던 것 (녹화가 옮겨 둔 것)
    waypoints/<던전>_<난이도>@<번호>.json          공유 서버에서 받은 것

고른 것은 settings.json 의 routes 에 {"<던전>_<난이도>": "파일 이름"} 으로 남는다.
고른 파일이 없어졌으면 녹화 파일, 그것도 없으면 목록의 첫 번째로 돈다.

공유 서버(bpsr-routes, Cloudflare Worker)는 경로 파일과 올린 사람 이름, 날짜, 클리어/실패 수를
보관한다. 서버를 부르는 일은 전부 패널을 멈추지 않도록 따로 도는 스레드에서 한다.
"""

import glob
import hashlib
import json
import math
import os
import re
import threading
from datetime import datetime
from typing import Callable, List, NamedTuple, Optional

import requests

WAYPOINT_DIR = "waypoints"
SERVER = "https://bpsr-routes.bpsr-relay.workers.dev"
# 길드 안에서만 쓰는 값이라 숨기지 않는다. 아무 웹페이지나 서버를 부르지 못하게 하는 정도의 용도.
GUILD_KEY = "bpsr-guild-routes-1"
TIMEOUT = 15
MAX_UPLOAD = 600 * 1024
MAX_TITLE = 20
ROUTE_MASTER_LEVELS = ("1", "6")     # master levels that are farmed; each has its own route files


class RouteFile(NamedTuple):
    name: str           # waypoints 폴더 기준 파일 이름 (backup/... 포함)
    kind: str           # "mine" / "backup" / "shared"
    label: str
    shared_id: str      # 서버의 번호 (받았거나 내가 올린 것). 없으면 ""
    recorder: str = ""  # 녹화한 캐릭터 이름 (이 PC에서 녹화했을 때만)


def key_of(file_id: str, difficulty: str) -> str:
    """difficulty 는 난이도 또는 마스터 단계까지 붙은 이름 (variant 참고)."""
    return f"{file_id}_{difficulty}"


# 마스터는 단계마다 길·기믹이 달라서 (사용자: 마스터 6 은 다른 파일) 단계별로 파일을 나눈다.
# 예전 파일·저장소의 'Master' 는 마스터 1 이다. 그래서 1단계는 이름을 그대로 'Master', 그 밖은 'Master6' 처럼 붙인다.
def variant(difficulty: str, level=None) -> str:
    """파일·저장소에 쓰는 난이도 이름: Hard / Master(=마스터 1) / Master6 …"""
    if difficulty != "Master":
        return difficulty
    try:
        n = int(level or 1)
    except (TypeError, ValueError):
        n = 1
    return "Master" if n <= 1 else f"Master{n}"


def split_variant(v: str):
    """variant 의 반대: ('Master', '6') / ('Hard', None)."""
    if v.startswith("Master"):
        return "Master", (v[6:] or "1")
    return v, None


def variant_label(v: str) -> str:
    base, level = split_variant(v)
    name = {"Normal": "노멀", "Hard": "하드", "Master": "마스터"}.get(base, base)
    return f"{name} {level}" if level else name


def _meta(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        m = data.get("metadata") if isinstance(data, dict) else None
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def _date(text: str) -> str:
    """저장된 시각을 이 PC 시간으로 'MM-DD HH:MM'. 서버의 시각은 UTC(끝이 Z)다."""
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        if t.tzinfo is not None:
            t = t.astimezone()
        return t.strftime("%m-%d %H:%M")
    except ValueError:
        return "날짜 모름"


def when(text: str) -> str:
    return _date(text)


def _stamp_date(name: str) -> str:
    m = re.search(r"\.(\d{8})_(\d{6})\.json$", name)
    if not m:
        return "날짜 모름"
    d, t = m.group(1), m.group(2)
    return f"{d[4:6]}-{d[6:8]} {t[:2]}:{t[2:4]}"


def rate_text(clears: int, fails: int) -> str:
    total = clears + fails
    if total <= 0:
        return "기록 없음"
    return f"클리어 {round(clears * 100 / total)}% ({total}판)"


def path_hash(positions: list) -> str:
    """웨이포인트 길만의 지문 (이름표는 빼고, 점을 1cm 로 반올림). 저장소의 pathHash 와 같은 값."""
    def cm(v) -> int:
        try:
            return math.floor(float(v or 0) * 100 + 0.5)
        except (TypeError, ValueError):
            return 0
    text = ";".join(",".join(str(cm(p.get(k))) for k in ("x", "y", "z")) for p in positions)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def server_hashes() -> set:
    """저장소에 있는 모든 웨이포인트의 길 지문."""
    return set(_call("GET", "/routes/hashes").get("hashes", []))


def _recorder(meta: dict) -> str:
    """이 PC에서 녹화한 파일이면 녹화한 캐릭터 이름 (이름이 적히기 전의 녹화는 "")."""
    return str(meta.get("recorder") or "") if meta.get("local") else ""


def local_routes(file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> List[RouteFile]:
    """이 던전·난이도로 고를 수 있는 경로 파일. 녹화 → 받은 것 → 이전 녹화(새 것부터) 순서."""
    key = key_of(file_id, difficulty)
    out: List[RouteFile] = []
    main = os.path.join(base, key + ".json")
    if os.path.exists(main):
        m = _meta(main)
        up = str(m.get("uploaded_id") or "")
        # 프로그램에 들어 있던 경로와 이 PC에서 녹화한 것을 구별한다 (녹화가 local 을 적는다)
        who = "내 녹화" if m.get("local") else "예전 파일"
        title = f"{m['title']} · " if m.get("title") else ""
        out.append(RouteFile(key + ".json", "mine",
                             f"{title}{who} · {_date(m.get('recorded_at', ''))}" + (" · 올림" if up else ""), up,
                             _recorder(m)))
    for path in sorted(glob.glob(os.path.join(glob.escape(base), glob.escape(key) + "@*.json"))):
        m = _meta(path)
        sh = m.get("shared") if isinstance(m.get("shared"), dict) else {}
        title = f"{sh['title']} · " if sh.get("title") else ""
        out.append(RouteFile(os.path.basename(path), "shared",
                             f"{title}{sh.get('uploader', '?')} · {_date(sh.get('created', ''))} · 받음",
                             str(sh.get("id", ""))))
    backups = glob.glob(os.path.join(glob.escape(os.path.join(base, "backup")), glob.escape(key) + ".*.json"))
    for path in sorted(backups, reverse=True):
        name = os.path.basename(path)
        m = _meta(path)
        up = str(m.get("uploaded_id") or "")
        title = f"{m['title']} · " if m.get("title") else ""
        out.append(RouteFile("backup/" + name, "backup",
                             f"{title}이전 파일 · {_stamp_date(name)}" + (" · 올림" if up else ""), up,
                             _recorder(m)))
    return out


def has_route(file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> bool:
    return bool(local_routes(file_id, difficulty, base))


def run_routes(file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> List[RouteFile]:
    """Routes selectable for a run: this level's own files first, then the other master level's files,
    labelled with the level they were made for. Runs on a borrowed file are not reported (see borrowed)."""
    out = local_routes(file_id, difficulty, base)
    if difficulty.startswith("Master"):
        for lv in ROUTE_MASTER_LEVELS:
            other = variant("Master", lv)
            if other != difficulty:
                out += [r._replace(label=f"[{variant_label(other)} 파일] {r.label}")
                        for r in local_routes(file_id, other, base)]
    return out


def borrowed(path: str, file_id: str, difficulty: str) -> bool:
    """이 경로 파일이 다른 단계의 것인가 (마스터 6 에서 마스터 1 파일을 쓰거나 그 반대)."""
    name = os.path.basename(path)
    key = key_of(file_id, difficulty)
    return not (name == key + ".json" or name.startswith(key + "@") or name.startswith(key + "."))


def chosen(settings, file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> Optional[RouteFile]:
    """settings 에서 고른 경로. 고른 파일이 없어졌으면 목록의 첫 번째(보통 내 녹화)."""
    items = run_routes(file_id, difficulty, base)
    want = (getattr(settings, "routes", None) or {}).get(key_of(file_id, difficulty), "")
    for r in items:
        if r.name == want:
            return r
    return items[0] if items else None


def chosen_path(settings, file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> str:
    r = chosen(settings, file_id, difficulty, base)
    return os.path.join(base, r.name) if r else os.path.join(base, key_of(file_id, difficulty) + ".json")


def choose(settings, file_id: str, difficulty: str, name: str) -> None:
    routes = dict(getattr(settings, "routes", None) or {})
    routes[key_of(file_id, difficulty)] = name
    settings.routes = routes


def is_dealer(path: str) -> bool:
    """Route made for a dealer: skip the boss gimmicks that somebody else in the party takes."""
    return _meta(path).get("boss_dealer") is True


def shared_id_of(path: str) -> str:
    """이 경로 파일의 서버 번호 (받은 것이거나 내가 올린 것). 없으면 ""."""
    m = _meta(path)
    sh = m.get("shared")
    if isinstance(sh, dict) and sh.get("id"):
        return str(sh["id"])
    return str(m.get("uploaded_id") or "")


# --- 서버 ---------------------------------------------------------------------


class ServerError(Exception):
    pass


def _call(method: str, path: str, **kw) -> dict:
    try:
        r = requests.request(method, SERVER + path, timeout=TIMEOUT,
                             headers={"X-Guild-Key": GUILD_KEY, "Content-Type": "application/json"}, **kw)
    except requests.RequestException as e:
        raise ServerError(f"서버에 연결하지 못했습니다 ({type(e).__name__})")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200 or not data.get("ok"):
        raise ServerError(str(data.get("error") or f"서버 오류 {r.status_code}"))
    return data


ROLE_NAME = {1: "딜", 2: "힐", 3: "탱"}
MIN_RUNS = 3            # 성공률을 비교할 만큼 돌았다고 보는 판 수


def server_all(device: str = "") -> List[dict]:
    """서버의 모든 웨이포인트 요약 (파일 내용 없이). 던전·난이도별로 묶는 것은 받는 쪽에서."""
    return list(_call("GET", "/routes/all", params={"device": device}).get("routes", []))


def tally(item: dict, cls_id: int = 0, role: int = 0) -> tuple:
    """(성공, 실패): cls_id 를 주면 그 직업, role 을 주면 그 역할, 둘 다 없으면 전체."""
    if not cls_id and not role:
        return int(item.get("clears", 0)), int(item.get("fails", 0))
    c = f = 0
    for s in item.get("stats", []):
        if (cls_id and s.get("cls_id") == cls_id) or (not cls_id and role and s.get("role") == role):
            c += int(s.get("clears", 0))
            f += int(s.get("fails", 0))
    return c, f


def rank(items: List[dict], my: Optional[dict]) -> List[dict]:
    """좋은 순서. 내 직업으로 MIN_RUNS 판 이상 돈 것 (그 성공률 높은 순) → 같은 역할로 그만큼 돈 것
    → 전체로 그만큼 돈 것 → 나머지 (최신순). 같은 단계 안에서는 성공률, 판 수, 최신 순."""
    keys = []
    if my and my.get("cls_id"):
        keys.append({"cls_id": my["cls_id"]})
    if my and my.get("role"):
        keys.append({"role": my["role"]})
    keys.append({})

    def score(it):
        for tier, k in enumerate(keys):
            c, f = tally(it, **k)
            if c + f >= MIN_RUNS:
                return (tier, -c / (c + f), -(c + f), _neg_time(it))
        return (len(keys), 0, 0, _neg_time(it))
    return sorted(items, key=score)


def _neg_time(it: dict) -> tuple:
    """최신이 앞에 오도록 하는 정렬 열쇠 (ISO 시각 문자열)."""
    return tuple(-ord(ch) for ch in str(it.get("created", "")))


def recommend(items: List[dict], my: Optional[dict]) -> Optional[dict]:
    """추천 하나 = rank 의 맨 앞 (하나뿐이면 그것)."""
    ranked = rank(items, my)
    return ranked[0] if ranked else None


def class_text(item: dict) -> str:
    """올린 사람의 직업. 직업을 모르면 역할만."""
    cls, spec = item.get("cls") or "", item.get("spec") or ""
    if cls:
        return cls + (f"({spec})" if spec else "")
    return ROLE_NAME.get(int(item.get("role", 0) or 0), "")


def server_list(file_id: str, difficulty: str, device: str = "") -> List[dict]:
    """[{id, uploader, created, points, clears, fails, mine}] 새 것부터."""
    return list(_call("GET", "/routes", params={"key": key_of(file_id, difficulty), "device": device}).get("routes", []))


def download(item: dict, file_id: str, difficulty: str, base: str = WAYPOINT_DIR) -> str:
    """서버의 경로 하나를 받아 waypoints/<키>@<번호>.json 으로 저장한다. 저장한 파일 이름."""
    rid = str(item["id"])
    data = _call("GET", f"/routes/{rid}").get("route")
    if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
        raise ServerError("받은 파일이 웨이포인트 형식이 아닙니다")
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    meta.pop("uploaded_id", None)
    meta["shared"] = {"id": rid, "uploader": item.get("uploader", ""), "created": item.get("created", ""),
                      "title": item.get("title", "")}
    data["metadata"] = meta
    name = f"{key_of(file_id, difficulty)}@{rid}.json"
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, name), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return name


def upload(name: str, file_id: str, difficulty: str, uploader: str, device: str,
           base: str = WAYPOINT_DIR, my: Optional[dict] = None, title: str = "") -> str:
    """내 녹화 하나를 올린다. 서버 번호를 돌려주고, 파일에도 적어 둔다 (클리어 기록을 보내려고)."""
    path = os.path.join(base, name)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if len(text.encode("utf-8")) > MAX_UPLOAD:
        raise ServerError("파일이 너무 큽니다")
    data = json.loads(text)
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    if not meta.get("local") or meta.get("recorder") != uploader:
        raise ServerError("내 캐릭터 이름으로 녹화한 웨이포인트만 올릴 수 있습니다")
    title = title.strip()[:MAX_TITLE]
    my = my or {}
    body = {"key": key_of(file_id, difficulty), "uploader": uploader, "device": device, "title": title,
            "role": my.get("role", 0), "cls_id": my.get("cls_id", 0), "cls": my.get("cls", ""),
            "spec": my.get("spec", ""),
            "route": {"metadata": {k: v for k, v in meta.items() if k not in ("uploaded_id", "shared")},
                      "positions": data.get("positions", [])}}
    rid = str(_call("POST", "/routes", data=json.dumps(body, ensure_ascii=False).encode("utf-8"))["id"])
    meta["uploaded_id"] = rid
    if title:
        meta["title"] = title
    data["metadata"] = meta
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return rid


def claim_migrated(name: str, base: str = WAYPOINT_DIR) -> int:
    """설치할 때 예전 오토던전에서 옮겨 온 녹화(migrated, 녹화자 없음)에 지금 캐릭터 이름을 적는다."""
    n = 0
    for sub in ("", "backup"):
        folder = os.path.join(base, sub)
        if not os.path.isdir(folder):
            continue
        for fn in os.listdir(folder):
            path = os.path.join(folder, fn)
            if not fn.endswith(".json") or "@" in fn:
                continue
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                meta = data.get("metadata")
                if isinstance(meta, dict) and meta.get("migrated") and not meta.get("recorder"):
                    meta["recorder"] = name
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2, ensure_ascii=False)
                    n += 1
            except (OSError, ValueError):
                continue
    return n


def forget_upload(name: str, base: str = WAYPOINT_DIR) -> None:
    """서버에서 지운 내 녹화 파일에 적어 둔 서버 번호를 지운다 (다시 올릴 수 있게)."""
    path = os.path.join(base, name)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        meta = data.get("metadata")
        if isinstance(meta, dict) and meta.pop("uploaded_id", None) is not None:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
    except (OSError, ValueError):
        pass


def delete(rid: str, device: str) -> None:
    _call("DELETE", f"/routes/{rid}", params={"device": device})


# 지금 캐릭터의 직업. agent 가 게임에서 읽어 넣는다 (판 결과를 직업별로 세려고).
MY_CLASS: Optional[dict] = None


def report(rid: str, ok: bool, device: str) -> None:
    my = MY_CLASS or {}
    _call("POST", f"/routes/{rid}/result", data=json.dumps(
        {"ok": bool(ok), "device": device, "role": my.get("role", 0), "cls_id": my.get("cls_id", 0)}).encode("utf-8"))


def report_async(path: str, ok: bool, device: str, log: Callable[[str], None] = lambda s: None) -> None:
    """판이 끝났을 때 그 경로의 클리어/실패를 서버에 보낸다. 서버 번호가 없는 경로면 보내지 않는다."""
    rid = shared_id_of(path)
    if not rid or not device:
        return

    def work():
        try:
            report(rid, ok, device)
        except Exception as e:      # 기록을 못 보낸 것으로 봇이 멈추면 안 된다
            log(f"[공유] 클리어 기록을 보내지 못했습니다: {e}")

    threading.Thread(target=work, daemon=True).start()


class Job:
    """서버 일 하나를 스레드에서 돌린다. 끝나면 done 콜백을 부른다 (패널 루프가 아닌 스레드에서)."""

    def __init__(self, work: Callable[[], object], done: Callable[[object, Optional[str]], None]):
        self.busy = True

        def run():
            try:
                result, err = work(), None
            except ServerError as e:
                result, err = None, str(e)
            except Exception as e:
                result, err = None, f"{type(e).__name__}: {e}"
            self.busy = False
            done(result, err)

        threading.Thread(target=run, daemon=True).start()
