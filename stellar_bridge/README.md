# Stellar.BotBridge

던전 봇(`bpsr_runner`)이 게임 안에서 일을 시키기 위한 Stellar 플러그인.

게임 클라이언트마다 로컬 API(127.0.0.1, 포트 8990부터 빈 것 하나)를 열고, 네 가지를 한다.

- **이동**: 봇이 "이 좌표로 가라"고 하면 게임이 매 프레임 읽는 이동 스틱 값을 바꿔치기한다.
  키를 누르지 않으므로 창이 포커스를 잃어도 움직이고, 방향을 실제 카메라 축으로 변환하므로
  봇 쪽에서 캘리브레이션을 할 필요가 없다.
- **상태**: 위치, 장면, 로딩/컷신 여부, 전투 여부, 던전 진행 상태, 파티 역할을 알려준다.
- **적 목록** (0.3.0~): 게임 클라이언트가 지금 알고 있는 몬스터의 id, HP, 위치를 알려준다.
  위치(`/state`)와 합치면 패킷 감청 프로그램(StarResonanceAPIV5.exe) 없이 봇이 돈다.
- **Lua 실행**: 게임의 Lua 상태에서 코드를 돌리고 결과를 돌려준다. F 상호작용이나 던전
  입장처럼 아직 키/마우스로 하는 동작을 게임 재시작 없이 하나씩 찾아 옮기기 위한 통로다.

## API

모든 요청에 `X-Bot-Bridge: 1` 헤더가 필요하다 (브라우저에 열린 웹페이지가 못 부르게 막는 용도).

| 요청 | 동작 |
|---|---|
| `GET /ping` | 버전, 포트, 게임 프로세스 pid |
| `GET /state` | 현재 상태 (아래) |
| `GET /move?x=&z=[&scale=1][&radius=0.3][&ttl=0.6]` | (x, z)로 걷는다. `radius` 안에 들면 스스로 멈춘다 |
| `GET /stop` | 멈춘다 |
| `GET /enemies[?r=반경][&dicts=MonsterDict,BossDict]` | 몬스터 목록 (아래) |
| `POST /lua` (본문 = Lua 코드) | 게임 안에서 실행. `{"lua_ok": bool, "result": 문자열 또는 null}` |
| `GET /resume` | 게임 안 패널에서 누른 '봇 정지'를 푼다 |

- `/move`는 `ttl`초 동안만 유효하다. 봇이 계속 다시 보내야 하고, 봇이 죽으면 캐릭터는 스스로 멈춘다.
- `/lua`의 코드는 `return`으로 값을 돌려준다. 값은 `tostring()` 된다. 코드가 오류를 내면
  (문법 오류 포함) `lua_ok`가 false이고 `result`에 오류 메시지가 들어간다. 게임의 메인 스레드에서
  한 프레임 안에 돌기 때문에 오래 걸리는 코드는 게임을 그만큼 멈춘다.
- `/state`의 주요 값: `x y z yaw`, `scene`, `ui_loading ui_cutscene ui_popup ui_menu`,
  `in_combat`, `dungeon_flow`(Ready/Playing/End/Settlement…), `dungeon_outcome`,
  `in_party is_leader party[]`, `stop_requested`, `port pid char_name`.

### /enemies

게임의 엔티티 매니저(`Panda.ZGame.ZEntityMgr`)가 종류별로 들고 있는 목록을 그대로 읽는다.
게임 어셈블리는 컴파일 참조가 아니라서 전부 리플렉션이고, 게임 업데이트로 이름이 바뀌면
예외 대신 응답의 `errors`에 무엇을 못 찾았는지 적힌다.

```
{"ok":true, "version":"0.3.0", "in_world":true, "scene":"...", "has_pos":true, "x":..,"y":..,"z":..,
 "via":"keys", "total":12, "dicts":{"MonsterDict":11,"BossDict":1}, "errors":[],
 "enemies":[{"id":"...", "hp":1200, "max_hp":5000, "hp_src":"attr", "has_pos":true, "x":..,"y":..,"z":..,
             "dict":"BossDict", "boss":true, "elite":false, "summon":false, "belong_player":false,
             "in_view":true, "base_id":.., "ent_id":.., "top_summoner":"0", "type":"EntMonster", "name":".."}]}
```

- **걸러내지 않는다.** 죽은 것(hp 0), 위치를 모르는 것(`has_pos` false), 소환수도 그대로 준다.
  무엇을 적으로 볼지는 봇(`bpsr_runner/game_api.py`의 `usable_enemy`)이 정한다 - 그쪽은 게임을
  다시 켜지 않고 고칠 수 있다.
- `via`: 목록을 읽은 방식. `keys`(정상) / `enumerator` / `scan` 은 앞의 것이 실패했을 때의
  대체 경로, `empty` 는 주변에 아무것도 없음, `none` 은 전부 실패(`errors` 참고).
- `hp_src`: `attr`(게임의 HP 바가 읽는 값) / `wire`(전투 패킷에서 본 값) / `none`.
- `dicts`: 진단용으로 `NpcDict`, `CollectionDict`, `EntityDict`(전부) 같은 다른 목록도 볼 수 있다.
- 요청마다 게임의 메인 스레드에서 한 번 읽는다. 로딩 화면처럼 게임이 멈춰 있으면 1.5초 뒤
  `{"ok":false}`.

## 여러 클라이언트

게임을 여러 개 띄우면 플러그인이 각자 8990, 8991, … 순으로 포트를 잡는다. 봇은 자기가 보고 있는
게임 창의 pid와 `/ping`의 pid를 맞춰서 같은 클라이언트의 브리지를 고른다.

## 게임 안 패널

패널의 내용은 플러그인이 아니라 봇(`bpsr_runner/panel.py`)이 정한다. 플러그인은 몇 가지
부품(글자, 드롭다운, 스위치, -/+ 조절, 버튼)을 그릴 줄만 알고, 봇이 보낸 모델대로 그린 뒤
눌린 것을 돌려준다. 그래서 패널의 항목을 바꾸는 데는 게임 재시작이 필요 없다.

| 요청 | 동작 |
|---|---|
| `POST /ui/model` (본문 = JSON) | 패널에 보여줄 내용 전체 |
| `GET /ui/events` | 마지막 호출 뒤로 눌린 것들. 이 호출이 '봇이 살아 있다'는 신호이기도 하다 (4초 끊기면 패널이 '연결 안 됨') |

봇 쪽은 `run_agent.bat` (`python\python.exe -m bpsr_runner.agent`) - 창 없이 도는 프로그램이다.
(예전의 바깥 창 GUI `run_runner.bat` 은 없앴다.)


Stellar 런처에 **AutoDungeon** 타일이 생긴다 (게임 언어가 한국어면 **오토던전**. 프레임워크의
언어 목록에는 한국어가 없어서 게임의 `Z.LocalizationMgr:GetCurrentLanguageType()`을 직접 본다).
아이콘은 던전 미니맵 옆의 몬스터 머리 버튼(`ui/atlas/mainui/planetmemory/planetmemory_btn_monster_off`)을
게임 아틀라스에서 처음 한 번 잘라내 플러그인 데이터 폴더에 PNG로 저장해 두고 쓴다. 포트, 봇 연결 여부, 지금 받은 이동 명령, 파티 역할을
보여주고 **봇 정지** 버튼이 있다. 누르면 이동 명령을 더 받지 않고, 봇은 0.5초 안에 이를 알아채고
전체를 멈춘다. 봇을 다시 시작하면 자동으로 풀린다.

## 빌드 / 배포

```
dotnet build -c Release                  # 빌드만. 게임 폴더는 건드리지 않는다
dotnet build -c Release -p:Deploy=true   # <게임>\stellar\plugins\botbridge\ 로 복사
```

게임 설치 경로는 `Local.props`의 `GameInstallDir`. 플러그인은 게임 시작 시 로드되므로 배포 후
게임을 다시 켜야 한다. 로드되면 `BepInEx\LogOutput.log`에
`[BotBridge] v0.4.0 listening on 127.0.0.1:8990 (pid …)`이 찍힌다.

게임이 켜져 있으면 DLL이 잠겨 있어 복사가 실패한다. 게임을 끄고 프로젝트 루트의
`install_plugin.bat`을 실행하면 빌드해 둔 DLL만 넣어준다.

프레임워크가 올라가면 `Stellar.BotBridge.csproj`의 패키지 버전을 맞춰서 다시 빌드한다
(현재 2.20.0 기준).

## 끄기 / 제거

- 봇만 키 입력으로 되돌리기: 봇 옵션에서 "브리지로 이동" 끄기
- 플러그인 제거: `<게임>\stellar\plugins\botbridge\` 폴더 삭제

플러그인이 없거나 응답이 이상하면 봇은 알아서 키 입력으로 걷는다.

## 라이선스

`vendor/PlayerMoveDriver.cs`는 [StellarAutoGather](https://github.com/StellarProtocol/StellarAutoGather)에서
가져온 AGPL-3.0 코드다 (`vendor/NOTICE.md`). 그래서 이 플러그인 전체가 AGPL-3.0이다. 혼자 쓰는 데는
제약이 없지만, DLL을 남에게 배포하려면 소스도 같은 라이선스로 공개해야 한다.
