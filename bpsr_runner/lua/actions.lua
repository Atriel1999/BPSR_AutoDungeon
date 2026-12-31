-- 봇이 게임에 시키는 동작들. 키/마우스 대신 게임 자신의 함수를 부른다.
--
-- 이 파일은 통째로 한 번 실행되어 전역 __bb_act 테이블을 만든다. 그 뒤 봇은
-- "return __bb_act.leave()" 처럼 짧은 호출만 보낸다. (게임을 껐다 켜면 사라지므로
-- 봇은 호출 전에 테이블이 있는지 보고 없으면 다시 올린다.)
--
-- 각 함수가 부르는 게임 함수와 넘기는 값은 추측이 아니라, 사람이 직접 했을 때 게임이
-- 실제로 부른 것을 기록해서 그대로 옮긴 것이다 (2026-10-10, 침식·티나 노멀 1인):
--   입장      hero_dungeon_main_vm.AsyncStartEnterDungeon(1631, nil, <cancelSource>, 1, 0, 0)
--   던전 시작 hero_dungeon_main_vm.AsyncStartPlayingDungeon(<cancelSource>, false)
--   나가기    world_proxy.LeaveScene(<token>)
--   자동전투  PlayerEnt:SetLuaAttr(LocalAttr.EAutoBattleSwitch, bool) + AutoBattleChange 이벤트
--   스킵      컷신 화면의 스킵 버튼 컴포넌트 :doSkip()
--
-- 서버에 요청을 보내는 함수(Async...)는 게임 규칙대로 코루틴 안에서 불러야 한다.
-- 그래서 "시작만 시키고 바로 돌아온다". 됐는지는 봇이 게임 상태로 확인한다.

local A = {}
A.version = 40

-- Set below. enter() and reply_join() need it before the skill button view of the dungeon opens.
local install_guard

local function vm(name) return package.loaded["ui.view_model." .. name] end

-- 게임의 비동기 함수를 게임 방식(코루틴 + 취소 소스)으로 시작한다.
local function start(fn)
  local src = Z.CancelSource.Rent()
  Z.CoroUtil.create_coro_xpcall(function() fn(src) end)()
end

-- 던전 입장. 극한 공간 창에서 난이도/인원을 고르고 '던전 입장'을 누른 것과 같다.
--   dungeonId   던전+난이도마다 다르다 (던전 안의 scene 번호와 같다)
--   selectType  1 = 1인/2인
--   masterDiff  마스터 도전 난이도 (노멀/하드는 0). 마스터는 단계마다 id가 따로 있지
--               않고 이 값으로 고른다 (기록: 마스터 6 = (6565, nil, src, 1, 0, 6))
function A.enter(dungeonId, selectType, masterDiff)
  pcall(install_guard)
  local hero = vm("hero_dungeon_main_vm")
  if hero == nil then return "no vm" end
  start(function(src) hero.AsyncStartEnterDungeon(dungeonId, nil, src, selectType, 0, masterDiff) end)
  return "started"
end

-- 던전 안에서 시작 장치를 조사하고 '던전 오픈'을 누른 것과 같다. 파티장만 된다.
function A.start_dungeon()
  local hero = vm("hero_dungeon_main_vm")
  if hero == nil then return "no vm" end
  start(function(src) hero.AsyncStartPlayingDungeon(src, false) end)
  return "started"
end

-- 던전에서 나간다. 결산 창의 '나가기'와 '다음 단계'가 둘 다 이 요청으로 끝난다.
function A.leave()
  local wp = require("zproxy.world_proxy")
  start(function(src) wp.LeaveScene(src:CreateToken()) end)
  return "started"
end

-- 파티원: 파티장이 입장을 눌러서 확인 창이 떠 있는가. "1" / "0".
-- 그 창은 team_enter 라는 화면이다 (team_enter_vm.OpenEnterView 가 여는 것).
-- 던전 허브(Stellar.DungeonHub) 플러그인은 그 화면이 열리는 것을 막고 자기 창을 대신 띄운다.
-- 그때는 확인이 Z.UIMgr.__stellarDC 에 있다 (open = 떠 있음). 답하는 방법은 같다.
function A.join_pending()
  local names = Z.UIMgr:GetAllActiveViewNames()
  for name in string.gmatch(tostring(names), "[^\r\n]+") do
    if name == "team_enter" then return "1" end
  end
  local hub = rawget(Z.UIMgr, "__stellarDC")
  if type(hub) == "table" and hub.open == true and hub.native ~= true then return "1" end
  return "0"
end

-- 파티원: 지금 떠 있는 입장 확인을 자동 수락 플러그인(Stellar.AutoAccept)이 이미 받았는가. "1" / "0".
-- 그 플러그인은 확인 창을 처음 본 순간 __aa_seen 에 시각을 적고 __aa_done 을 false 로 두었다가,
-- 답을 보내면 __aa_done 을 true 로 바꾼다 (창이 닫히면 __aa_seen 을 지운다).
-- 같은 확인에 수락이 두 번 가면 서버가 그것을 다른 파티원의 수락으로 세는 것으로 보여서
-- (2026-10-14 기록), 둘이 함께 있으면 플러그인 쪽만 보낸다.
function A.join_handled()
  if rawget(_G, "__aa_seen") ~= nil and rawget(_G, "__aa_done") == true then return "1" end
  return "0"
end

-- 파티원: 파티장이 입장을 눌렀을 때 뜨는 확인에 답한다.
-- (게임의 team_enter_vm.AsyncReplyJoinActivity(agree, cancelToken) -> ReplyJoinActivity({isAgree}))
function A.reply_join(agree)
  pcall(install_guard)
  local team = vm("team_enter_vm")
  if team == nil then return "no vm" end
  start(function(src) team.AsyncReplyJoinActivity(agree, src:CreateToken()) end)
  return "started"
end

-- 파티 설명 (파티 정보와 파티 찾기에 나오는 글). 게임이 파티원 모두에게 알려주는 값이라,
-- 파티장 봇이 여기에 표시를 달아 "이 판은 오토던전으로 돌린다"는 것을 파티원 봇에게 알린다
-- (party_signal.py). 돌려주는 값: "<내가 파티장 0/1>|<파티 중 0/1>|<설명>"
function A.team_desc()
  local team = Z.VMMgr.GetVM("team")
  if not team.CheckIsInTeam() then return "0|0|" end
  local base = Z.DataMgr.Get("team_data").TeamInfo.baseInfo
  return (team.GetYouIsLeader() and "1" or "0") .. "|1|" .. tostring(base.desc or "")
end

-- 파티 설명을 바꾼다. 파티장만 된다. 목표, 공개 여부, 자동 매칭, 가입 조건은 지금 값 그대로
-- 다시 보낸다 (게임의 파티 설정 창이 '확인'을 누를 때 하는 것과 같은 요청이다:
-- team_vm.AsyncSetTeamTargetInfo(targetId, desc, autoMatch, show, joinCondition, token)).
function A.team_desc_set(desc)
  local team = Z.VMMgr.GetVM("team")
  if not team.CheckIsInTeam() then return "no_team" end
  if not team.GetYouIsLeader() then return "not_leader" end
  local base = Z.DataMgr.Get("team_data").TeamInfo.baseInfo
  if tostring(base.desc or "") == desc then return "same" end
  local cond = {}
  cond[Z.PbEnum("ETeamJoinCondition", "ETeamJoinConditionAbilityScore")] = base.fightPoint or 0
  cond[Z.PbEnum("ETeamJoinCondition", "ETeamJoinConditionSeasonAbilityScore")] = base.seasonStrength or 0
  start(function(src)
    team.AsyncSetTeamTargetInfo(base.targetId, desc, base.autoMatch, base.hallShow, cond, src:CreateToken())
  end)
  return "started"
end

-- 파티 정보를 서버에서 다시 받아온다 (설명이 방금 바뀌었는데 아직 안 온 경우를 위해).
function A.team_refresh()
  local team = Z.VMMgr.GetVM("team")
  if not team.CheckIsInTeam() then return "no_team" end
  start(function(src) team.AsyncGetTeamInfo(src:CreateToken()) end)
  return "started"
end

-- 자동전투의 현재 상태. "true" / "false", 알 수 없으면 "".
-- 게임이 스스로 쓰는 판정(GetLuaAutoBattle)을 그대로 읽는다.
function A.auto_battle_state()
  local ent = Z.EntityMgr.PlayerEnt
  if ent == nil then return "" end
  return tostring(ent:GetLuaAutoBattle() == true)
end

-- 봇이 자동전투를 켜 둔 동안 true. 아래의 가드가 이 값을 본다.
A.keep_auto = false

-- 스킬 버튼 화면(fighterbtns_view)의 refreshAutoBattleSwitch 는 PC 에서 '자동전투 버튼'
-- 설정(E.SettingID.AutoBattle)이 꺼져 있으면 EAutoBattleSwitch 를 false 로 되돌리고
-- StopPlayerAIBattle 을 부른다. 그리고 이 함수는 버프가 바뀔 때마다(onBuffChange) 불린다.
-- 그래서 던전에서는 켠 값이 1초도 못 버틴다 (마을에서는 버프 변화가 없어 유지됐다).
--
-- 봇이 켜 둔 동안에는 그 새로고침을 건너뛰게 한다. keep_auto 가 false 면 원래 함수가
-- 그대로 돈다. 원본은 전역에 한 번만 보관해서, 이 파일이 다시 실행돼도 껍데기 위에
-- 껍데기를 씌우지 않는다.
--
-- It has to be in place before the view of the dungeon opens. Installed only when auto battle was switched on inside
-- the dungeon, it did nothing for that run: in the logs up to 2027-01-01 all 12 first runs after a game start lost
-- auto battle (up to 190 times), none of the 225 later runs did so more than 10 times.
install_guard = function()
  local cls = package.loaded["ui.view.fighterbtns_view"]
  if type(cls) ~= "table" then return false end
  local orig = rawget(_G, "__bb_refresh_orig")
  if orig == nil then
    orig = cls.refreshAutoBattleSwitch
    if type(orig) ~= "function" then return false end
    rawset(_G, "__bb_refresh_orig", orig)
  end
  cls.refreshAutoBattleSwitch = function(self, ...)
    local act = rawget(_G, "__bb_act")
    if act ~= nil and act.keep_auto then return end
    return orig(self, ...)
  end
  return true
end

-- 자동전투를 켜거나 끈다. H 키는 누를 때마다 뒤집히는 토글이라 지금 상태를 모르면
-- 한 번 더 눌러 꺼버릴 수 있다. 여기서는 원하는 상태를 직접 지정한다.
-- 바뀐 뒤의 상태를 돌려준다 (값이 반영되는 데 한 프레임이 걸려서, 방금 바꾼 경우
-- 이 반환값은 아직 예전 상태일 수 있다. 잠깐 뒤에 auto_battle_state 로 확인할 것).
--
-- AutoBattleChange 이벤트는 일부러 보내지 않는다. 그 이벤트도 위의 새로고침을 부른다.
function A.auto_battle(want)
  local ent = Z.EntityMgr.PlayerEnt
  if ent == nil then return "" end
  A.keep_auto = want and install_guard()
  local attr = ent:GetLuaAttr(Z.LocalAttr.EAutoBattleSwitch)
  local switch = attr ~= nil and attr.Value == true
  if switch ~= want or (ent:GetLuaAutoBattle() == true) ~= want then
    ent:SetLuaAttr(Z.LocalAttr.EAutoBattleSwitch, want)
    if not want then
      pcall(function() Panda.ZGame.ZBattleUtils.StopPlayerAIBattle() end)
    end
  end
  return A.auto_battle_state()
end

-- 점프 버튼을 누르거나 뗀다. 게임의 점프 입력은 '눌림/뗌' 두 단계다.
-- 누르기만 하고 떼지 않으면 누르고 있는 것으로 처리되어 계속 떠오른다 (실제로 8m 가까이
-- 올라갔다). 그래서 반드시 짝을 맞춰 부른다 — 봇 쪽 jump() 가 누르고, 잠깐 뒤 뗀다.
function A.jump_button(pressed)
  Z.PlayerInputController:Jump(pressed)
  return "ok"
end

-- 부유(Flow)를 시작한다 - PC 의 Q (2단 점프 후 공중에서 호출).
function A.flow_start()
  Z.PlayerInputController:Flow(true)
  return "ok"
end

-- 팬텀 대시(E)를 시작/종료한다 - PC 의 E (환경 공명 능력2).
function A.phantom_dash(on)
  Z.PlayerInputController:Glide(on ~= false)
  return "ok"
end

-- 부유(Flow)를 끝내고 내려온다 - PC 의 Q. 화면의 부유 버튼(ui.player_ctrl_btns.flow_ctrl_btn)이
-- 부유 중에 눌리면 부르는 것과 같다: PlayerInputController:Flow(false). 부유 중이 아니면 아무것도 안 한다.
function A.flow_exit()
  local st = Z.EntityMgr.PlayerEnt:GetLuaLocalAttrState()
  if st ~= Z.PbEnum("EActorState", "ActorStateFlow") then return "not_flow" end
  Z.PlayerInputController:Flow(false)
  return "ok"
end

-- 대시 버튼(PC 의 Shift / 우클릭)을 누르거나 뗀다. 화면의 대시 버튼이 부르는 것과 같다.
-- 걷는 중에 한 번 눌렀다 떼면 대시한 뒤 달리기 모드가 되어, 멈출 때까지 빨리 달린다
-- (실측: 초당 4.1 -> 6.0). 점프처럼 '눌림/뗌' 두 단계라 짝을 맞춰 부른다.
function A.rush_button(pressed)
  Z.PlayerInputController:Rush(pressed)
  return "ok"
end

-- 녹화 중 점프 잡기. 매 프레임 캐릭터 상태를 보다가 '점프'로 바뀌는 순간의 위치를 쌓아 둔다.
-- 공중에서 한 번 더 누르면 낙하(14)에서 다시 점프(3)로 바뀌므로 2단 점프도 잡힌다 (실측).
-- 봇 프로그램이 녹화하는 동안 rec_jumps_take() 로 가져간다.
local REC_TIMER = "__bb_rec_jump"

function A.rec_jumps_start()
  rawset(_G, "__bb_rec_jumps", {})
  local jump = Z.PbEnum("EActorState", "ActorStateJump")
  local flow = Z.PbEnum("EActorState", "ActorStateFlow")
  local last = -1
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(REC_TIMER) end)
  Z.GlobalTimerMgr:StartFrameTimer(REC_TIMER, function()
    pcall(function()
      local ent = Z.EntityMgr.PlayerEnt
      if ent == nil then return end
      local st = ent:GetLuaLocalAttrState()
      if (st == jump and last ~= jump) or (st == flow and last ~= flow) then
        local p = ent:GetLocalAttrVirtualPos()
        local x, y, z = p.x or p[1], p.y or p[2], p.z or p[3]
        local kind = (st == flow) and "flow" or "jump"
        local q = rawget(_G, "__bb_rec_jumps")
        if q ~= nil and #q < 50 then q[#q + 1] = string.format("%.3f,%.3f,%.3f,%s", x, y, z, kind) end
      end
      last = st
    end)
  end, 1, -1)
  return "ok"
end

-- 정해 둔 자리에서 게임이 직접 뛴다. 매 프레임 캐릭터 위치를 보다가 (x, z) 의 r 안에 들거나,
-- pass_r 안까지 왔다가 멀어지기 시작하면(옆으로 스쳐 지나감) 점프를 누르고 몇 프레임 뒤 뗀다.
-- 봇 프로그램이 위치를 확인하는 간격(0.2~0.3초)으로는 달리기 속도(초당 6m)에서 1.5m 씩 움직여서
-- 점프 지점에 닿아 이동 명령이 멈춘 뒤에야 뛰었다 (서면 달리기 모드가 풀려 짧게 뛰고 떨어졌다).
-- 땅에 있을 때만 뛴다. 착지하자마자 다시 뛰는 자리(녹화한 사람이 연달아 뛴 곳)는 앞 점프에서
-- 내려오는 중에 이미 그 자리에 들어오는데, 그때 누르면 2단 점프로 써 버리고 착지한 뒤에는 뛰지 않아
-- 발판 밖으로 달려 나갔다 (거울 속의 심판 35·38·52·55번). 공중에서 자리에 들어왔으면 착지하는 프레임에 뛴다.
-- 상태: __bb_jump_at = "armed" / "done" / "expired" (ttl 프레임 안에 못 닿음) / "cancel"
local JUMP_TIMER = "__bb_jump_at"
local AIR_STATES = { [3] = true, [14] = true, [16] = true, [17] = true, [18] = true }   -- 점프, 낙하, 부유, 활공, 벽 타기 (EActorState)
local FLIGHT_TIMER = "__bb_flight"
local FLOW_SEQ_TIMER = "__bb_flow_seq"
local EXTRA_SKILL_TIMER = "__bb_extra_skill"

-- 뛴 뒤 착지할 때까지 지켜본다. 낙하(14) 중에 rescue_y 아래로 내려갔는데 아직 땅을 못 밟았으면
-- (거리가 모자라 발판 옆으로 떨어지는 중) 공중에서 한 번 더 뛴다 - 2단 점프. 평지 실측: 달리며 한 번
-- 4.5~6m, 2단 9.1m. 착지하면 __bb_flight = "landed|뛴 자리에서 거리|2단 점프 횟수".
-- 점프 진단 기록: 최근 점프 12개의 (누르기 전 8프레임 + 누른 뒤 50프레임) 상태·위치. 점프할 때만 쌓인다.
-- 점프 시간은 프레임 수가 아니라 실제 시간으로 잰다. 예전에는 '5프레임 누름, 착지 뒤 3프레임'처럼 셌는데
-- 이 PC(약 100fps)에 맞춘 값이라, FPS 가 다른 PC 에서는 누르는 시간·기다리는 시간이 달라졌다
-- (지인 PC 에서 같은 경로 낙사, 2026-12-15). 아래 값은 100fps 에서의 예전 동작과 같다.
local function now_s()
  local ok, t = pcall(function() return UnityEngine.Time.realtimeSinceStartup end)
  if ok and t then return t end
  return os.clock()
end
local JUMP_HOLD = 0.05          -- 점프 키를 누르고 있는 시간 (최소 2프레임)
local JUMP_GROUND_MIN = 0.03    -- 착지한 뒤 이만큼 연달아 땅에 있어야 누른다 (최소 2프레임)
local JUMP_VERIFY = 0.08        -- 뗀 뒤 이만큼 안에 안 뜨면 다시 누른다
local JUMP_TRIES = 4
local FLIGHT_NO_AIR = 0.30      -- 누른 뒤 이만큼 한 번도 안 뜨면 '착지(안 뜸)'로 끝낸다
local FLIGHT_MAX = 2.4

-- 점프 진단 기록: 최근 점프 12개의 (누르기 전 8프레임 + 누른 뒤 50프레임) 상태·위치·누른 뒤 ms. 점프할 때만 쌓인다.
local function trace_new(pre)
  local all = rawget(_G, "__bb_jtrace")
  if all == nil then all = {} rawset(_G, "__bb_jtrace", all) end
  local t = { table.concat(pre or {}, " ") .. " |" }
  all[#all + 1] = t
  if #all > 12 then table.remove(all, 1) end
  rawset(_G, "__bb_jtrace_cur", t)
end

local function trace_add(f, st, x, y, z, ms)
  local t = rawget(_G, "__bb_jtrace_cur")
  if t ~= nil and #t < 52 then t[#t + 1] = string.format("%d:%d:%.2f:%.2f:%.2f:%d", f, st, x, y, z, ms) end
end

function A.jump_trace()
  local all = rawget(_G, "__bb_jtrace") or {}
  local out = {}
  for i = 1, #all do out[#out + 1] = table.concat(all[i], " ") end
  return table.concat(out, "\n")
end

local function watch_flight(sx, sz, rescue_y)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLIGHT_TIMER) end)
  rawset(_G, "__bb_flight", "air")
  local t0 = now_s()
  local frames, seen_air, rescued, release_at = 0, false, 0, nil
  Z.GlobalTimerMgr:StartFrameTimer(FLIGHT_TIMER, function()
    local ok = pcall(function()
      frames = frames + 1
      local el = now_s() - t0
      if release_at ~= nil then
        if el >= release_at then release_at = nil Z.PlayerInputController:Jump(false) end
        return
      end
      local ent = Z.EntityMgr.PlayerEnt
      local st = ent:GetLuaLocalAttrState()
      local p = ent:GetLocalAttrVirtualPos()
      local px, py, pz = p.x or p[1], p.y or p[2], p.z or p[3]
      trace_add(frames, st, px, py, pz, math.floor(el * 1000))
      if AIR_STATES[st] then
        seen_air = true
        if st == 14 and rescued == 0 and rescue_y ~= nil and py < rescue_y then
          Z.PlayerInputController:Jump(true)
          release_at = el + JUMP_HOLD
          rescued = 1
        end
      elseif seen_air or el > FLIGHT_NO_AIR then
        local dx, dz = px - sx, pz - sz
        -- 4번째 칸: 한 번이라도 떴는가 (0 = 점프 입력이 무시됨), 5번째: 그때 상태
        rawset(_G, "__bb_flight", string.format("landed|%.1f|%d|%d|%d", math.sqrt(dx * dx + dz * dz), rescued,
                                                seen_air and 1 or 0, st or -1))
        Z.GlobalTimerMgr:StopFrameTimer(FLIGHT_TIMER)
        return
      end
      if el > FLIGHT_MAX then
        rawset(_G, "__bb_flight", "lost|0|" .. rescued)
        Z.GlobalTimerMgr:StopFrameTimer(FLIGHT_TIMER)
      end
    end)
    if not ok and release_at ~= nil then
      pcall(function() Z.PlayerInputController:Jump(false) end)
      release_at = nil
    end
  end, 1, -1)
end

function A.flight_state()
  return tostring(rawget(_G, "__bb_flight") or "")
end

-- 실제로 뛰어올랐다고 볼 상태: 점프(3), 부유(16), 활공(17), 벽 타기(18). 낙하(14)는 아니다 - 앞 점프에서
-- 내려오는 중에 누른 것은 게임이 무시하는데(2026-12-15 02:25 38번 기록: 누른 뒤 14 만 14프레임, 0.84m)
-- 14 를 '떴다'로 세서 완료로 처리했고, 봇은 다음 지점(틈 위)으로 걸어갔다.
local JUMP_UP_STATES = { [3] = true, [16] = true, [17] = true, [18] = true }

function A.jump_at(x, z, r, pass_r, ttl_frames, rescue_y)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER) end)
  rawset(_G, "__bb_jump_at", "armed")
  rawset(_G, "__bb_jump_try", "0|0|-1")
  local t0 = now_s()
  local ttl = (ttl_frames or 240) / 60.0          -- 봇은 60fps 기준 프레임 수로 넘긴다
  local best, release_at, release_frames = 1e9, nil, 0
  local ground_since, ground_frames, tries, verify_until, took_off, first_st = nil, 0, 0, nil, false, -1
  local stood = false     -- 걸어 둔 뒤 한 번이라도 땅에 제대로 섰는가 (앞 점프에서 내려오는 중이면 false)
  local ring = {}
  local function press(px, pz, st, el)
    trace_new(ring)
    Z.PlayerInputController:Jump(true)
    release_at = el + JUMP_HOLD
    release_frames = 0
    tries = tries + 1
    verify_until = nil
    if tries == 1 then first_st = st end
    watch_flight(px, pz, rescue_y)
  end
  local function finish(ok)
    rawset(_G, "__bb_jump_try", string.format("%d|%d|%d", tries, ok and 1 or 0, first_st))
    rawset(_G, "__bb_jump_at", "done")
    Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER)
  end
  Z.GlobalTimerMgr:StartFrameTimer(JUMP_TIMER, function()
    local ok = pcall(function()
      local el = now_s() - t0
      local ent = Z.EntityMgr.PlayerEnt
      local st = ent:GetLuaLocalAttrState()
      local air = AIR_STATES[st] == true
      if air then
        ground_since, ground_frames = nil, 0
      else
        if ground_since == nil then ground_since = el end
        ground_frames = ground_frames + 1
      end
      local settled = (not air) and ground_frames >= 2 and (el - ground_since) >= JUMP_GROUND_MIN
      if settled then stood = true end
      if tries == 0 then
        local q = ent:GetLocalAttrVirtualPos()
        ring[#ring + 1] = string.format("%d:%.2f:%.2f:%.2f:%d", st, q.x or q[1], q.y or q[2], q.z or q[3],
                                        math.floor(el * 1000))
        if #ring > 8 then table.remove(ring, 1) end
      end
      if release_at ~= nil then
        if tries > 0 and JUMP_UP_STATES[st] then took_off = true end
        release_frames = release_frames + 1
        if el >= release_at and release_frames >= 2 then
          release_at = nil
          Z.PlayerInputController:Jump(false)
          if took_off then finish(true) else verify_until = el + JUMP_VERIFY end
        end
        return
      end
      if verify_until ~= nil then
        -- 눌렀는데 아직 안 떴다: 조금 더 보고, 끝내 안 뜨면 땅에 선 채로 다시 누른다.
        -- 떨어지는 중(14)이면 땅에 닿을 때까지 기다린다 (발판 밖으로 떨어지는 것은 watch_flight 의 2단 점프 몫).
        if JUMP_UP_STATES[st] then finish(true) return end
        if el >= verify_until and not air then
          if tries >= JUMP_TRIES then finish(false) return end
          local p = ent:GetLocalAttrVirtualPos()
          press(p.x or p[1], p.z or p[3], st, el)
        elseif el >= verify_until + 1.5 then
          finish(false)
        end
        return
      end
      if el > ttl then
        rawset(_G, "__bb_jump_at", "expired")
        Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER)
        return
      end
      local p = ent:GetLocalAttrVirtualPos()
      local dx, dz = (p.x or p[1]) - x, (p.z or p[3]) - z
      local d = math.sqrt(dx * dx + dz * dz)
      -- 발판 끝을 걸어 넘어 떨어지기 시작함: 땅에 섰다가 떨어질 때만. 앞 점프에서 내려오는 중의 14 는 아니다.
      local edge_fall = (st == 14 and stood and best <= pass_r and d > best + 0.15)
      if (settled or edge_fall) and (d <= r or (best <= pass_r and d > best + 0.15)) then
        rawset(_G, "__bb_jump_d", d)
        press(p.x or p[1], p.z or p[3], st, el)
      end
      if d < best then best = d end
    end)
    if not ok and release_at ~= nil then
      pcall(function() Z.PlayerInputController:Jump(false) end)
      release_at = nil
    end
  end, 1, -1)
  return "ok"
end

function A.jump_try_state()
  return tostring(rawget(_G, "__bb_jump_try") or "")
end

-- 1단 점프 직후 2단 점프 -> 부유(Q) 를 순서대로 실행한다. 시각은 1단 점프를 뗀 뒤 초 (예전 100fps 의
-- 16·32·44·60 프레임과 같다 - FPS 가 달라도 같은 시각에 누른다).
local FLOW_DOUBLE, FLOW_Q1, FLOW_Q2, FLOW_END = 0.16, 0.32, 0.44, 0.60
local function start_flow_seq()
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER) end)
  local flow_state = Z.PbEnum("EActorState", "ActorStateFlow")
  local t0 = now_s()
  local rel_at, rel_frames, done2, q1, q2 = nil, 0, false, false, false
  Z.GlobalTimerMgr:StartFrameTimer(FLOW_SEQ_TIMER, function()
    local ok = pcall(function()
      local el = now_s() - t0
      if rel_at ~= nil then
        rel_frames = rel_frames + 1
        if el >= rel_at and rel_frames >= 2 then rel_at = nil Z.PlayerInputController:Jump(false) end
        return
      end
      local ent = Z.EntityMgr.PlayerEnt
      local st = ent and ent:GetLuaLocalAttrState() or 0
      if st == flow_state then
        Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER)
        return
      end
      if not done2 and el >= FLOW_DOUBLE then
        -- 2단 점프
        done2 = true
        Z.PlayerInputController:Jump(true)
        rel_at, rel_frames = el + JUMP_HOLD, 0
      elseif done2 and not q1 and el >= FLOW_Q1 then
        -- 부유(Q) 시작
        q1 = true
        Z.PlayerInputController:Flow(true)
      elseif q1 and not q2 and el >= FLOW_Q2 then
        q2 = true
        Z.PlayerInputController:Flow(true)
      elseif el > FLOW_END then
        Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER)
      end
    end)
    if not ok and rel_at ~= nil then
      pcall(function() Z.PlayerInputController:Jump(false) end)
      rel_at = nil
    end
  end, 1, -1)
end

-- (x, z) 에서 2단 점프 후 부유(Q)를 실행한다. jump_at 과 같은 상태 변수(__bb_jump_at)를 쓴다.
function A.flow_at(x, z, r, pass_r, ttl_frames)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER) end)
  rawset(_G, "__bb_jump_at", "armed")
  local t0 = now_s()
  local ttl = (ttl_frames or 240) / 60.0          -- 봇은 60fps 기준 프레임 수로 넘긴다
  local best, release_at, release_frames = 1e9, nil, 0
  Z.GlobalTimerMgr:StartFrameTimer(JUMP_TIMER, function()
    local ok = pcall(function()
      local el = now_s() - t0
      if release_at ~= nil then
        release_frames = release_frames + 1
        if el >= release_at and release_frames >= 2 then
          release_at = nil
          Z.PlayerInputController:Jump(false)
          rawset(_G, "__bb_jump_at", "done")
          Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER)
          start_flow_seq()
        end
        return
      end
      if el > ttl then
        rawset(_G, "__bb_jump_at", "expired")
        Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER)
        return
      end
      local ent = Z.EntityMgr.PlayerEnt
      local p = ent:GetLocalAttrVirtualPos()
      local dx, dz = (p.x or p[1]) - x, (p.z or p[3]) - z
      local d = math.sqrt(dx * dx + dz * dz)
      local st = ent:GetLuaLocalAttrState()
      local air = AIR_STATES[st] == true
      if d <= r or (best <= pass_r and d > best + 0.15) then
        if not air then
          Z.PlayerInputController:Jump(true)
          release_at, release_frames = el + JUMP_HOLD, 0
          rawset(_G, "__bb_jump_d", d)
        elseif st ~= 16 then
          -- 이미 낙하 중(공중)에 부유 지점에 닿았으면 바로 부유(Q)를 켠다.
          Z.PlayerInputController:Flow(true)
          rawset(_G, "__bb_jump_d", d)
          rawset(_G, "__bb_jump_at", "done")
          Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER)
          return
        end
      end
      if d < best then best = d end
    end)
    if not ok and release_at ~= nil then
      pcall(function() Z.PlayerInputController:Jump(false) end)
      release_at = nil
    end
  end, 1, -1)
  return "ok"
end

-- 일반 공격 버튼(슬롯 1)을 누르고 hold 프레임 뒤 뗀다 (공중 낙하 공격 등, 키/마우스 입력 없음). 기본 4프레임.
function A.normal_attack(hold)
  Z.PlayerInputController:Attack(1, true)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EXTRA_SKILL_TIMER) end)
  -- hold 는 예전 100fps 기준 프레임 수 -> 초 (FPS 가 달라도 같은 시간 누른다, 최소 2프레임)
  local until_t, n = now_s() + (tonumber(hold) or 4) / 100.0, 0
  Z.GlobalTimerMgr:StartFrameTimer(EXTRA_SKILL_TIMER, function()
    n = n + 1
    if n >= 2 and now_s() >= until_t then
      pcall(function() Z.PlayerInputController:Attack(1, false) end)
      Z.GlobalTimerMgr:StopFrameTimer(EXTRA_SKILL_TIMER)
    end
  end, 1, -1)
  return "ok"
end

-- 추가 스킬(~) 슬롯(ExtraSlot_1..4, Interactive)에 활성화된 스킬이 있으면 바로 사용한다.
-- force=true 이면 슬롯 조회가 비어도 11(ExtraSlot_1)·111(Interactive)을 직접 눌러준다.
-- 사용했으면 "<slotId>|<skillId>", 없으면 "".
function A.use_extra_skill(force)
  local found_sid, found_sk = nil, 0
  pcall(function()
    local slots = Z.ContainerMgr.CharSerialize.slots.slots
    if slots ~= nil then
      for _, sid in ipairs({ 11, 12, 13, 14, 111 }) do
        local info = slots[sid]
        local sk = info and (info.skillBaseId or info.skillId) or 0
        if sk and sk ~= 0 then
          found_sid, found_sk = sid, sk
          break
        end
      end
    end
  end)
  if found_sid == nil then
    pcall(function()
      local view = Z.UIMgr:GetView("mainui")
      local fb = view and view.fighterBtnView
      if fb and type(fb.slotShow_) == "table" then
        for _, sid in ipairs({ 11, 12, 13, 14, 111 }) do
          if fb.slotShow_[sid] == true then
            found_sid, found_sk = sid, 1
            break
          end
        end
      end
    end)
  end
  -- 덴벨 방패 '[~] 모두 받아낸다!'(스킬 170130)는 슬롯 10 이다 (플러그인 0.7.0 추적, 2026-12-01: ~ 키 ->
  -- processAttacks(액션 51) -> Attack(10, true) -> onInputSkill(10, 170130)). 위의 11~14/111 조회에는 안 잡힌다.
  if found_sid == nil then
    pcall(function()
      local sk = Z.SkillDataMgr:TryGetSkillIdBySlotId(10)
      if sk == 170130 then found_sid, found_sk = 10, sk end
    end)
  end
  local targets = found_sid and { found_sid } or (force and { 10 } or nil)
  if targets == nil then return "" end
  for _, sid in ipairs(targets) do
    pcall(function() Z.PlayerInputController:Attack(sid, true) end)
  end
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EXTRA_SKILL_TIMER) end)
  local until_t, n = now_s() + 0.03, 0        -- 예전 3프레임(100fps) = 0.03초, 최소 2프레임
  Z.GlobalTimerMgr:StartFrameTimer(EXTRA_SKILL_TIMER, function()
    n = n + 1
    if n >= 2 and now_s() >= until_t then
      for _, sid in ipairs(targets) do
        pcall(function() Z.PlayerInputController:Attack(sid, false) end)
      end
      Z.GlobalTimerMgr:StopFrameTimer(EXTRA_SKILL_TIMER)
    end
  end, 1, -1)
  return tostring(found_sid or targets[1]) .. "|" .. tostring(found_sk)
end

-- 내 버프의 층 수 (없으면 0). 예: 881613 '허식 침식' = 미망・검은 안개 요새 덴벨 보스전의 침식 수치.
local function buff_layer(buff_id)
  local n = 0
  pcall(function()
    local it = Z.BuffMgr:GetBuffItemMap(Z.EntityMgr.PlayerUuid)[buff_id]
    if it ~= nil then n = tonumber(it.Layer or it.layer or it.BuffLayer or 0) or 0 end
  end)
  return n
end

function A.buff_layer(buff_id)
  return tostring(buff_layer(buff_id))
end

-- 버프 층이 min 이상이 되는 프레임에 F(상호작용)를 누른다. 덴벨 보스전 기둥 정화: 침식이 80 이상일 때 눌러야
-- 한다 (사용자). 침식은 0.5초쯤마다 3씩 오르고 80 근처에서 금방 떨어져서(실측 77->60, 79->62) 봇이 띄엄띄엄
-- 확인하면 놓친다 - 그래서 게임이 매 프레임 본다. want_btn 이 0 이 아니면 그 버튼의 F 만 누른다.
-- 상태: __bb_erosion_press = "armed" / "done|층" / "expired|최고층" / "cancel"
local EROSION_TIMER = "__bb_erosion_press"

function A.press_on_buff(buff_id, min_layer, want_btn, ttl_frames)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EROSION_TIMER) end)
  rawset(_G, "__bb_erosion_press", "armed")
  local best = 0
  -- 봇은 ttl 초 x 240 으로 넘긴다 -> 실제 초 (+5초 여유: 봇 쪽 기다림이 먼저 끝나게)
  local deadline = now_s() + (ttl_frames or 9600) / 240.0 + 5.0
  Z.GlobalTimerMgr:StartFrameTimer(EROSION_TIMER, function()
    pcall(function()
      local n = buff_layer(buff_id)
      if n > best then best = n end
      if now_s() > deadline then
        rawset(_G, "__bb_erosion_press", "expired|" .. tostring(best))
        Z.GlobalTimerMgr:StopFrameTimer(EROSION_TIMER)
        return
      end
      if n < min_layer then return end
      local data = Z.DataMgr.Get("interaction_data")
      local list = data and data:GetData() or {}
      for i = 1, #list do
        local e = list[i]
        local uuid, cfg, seat = e:GetUuid(), e:GetInteractionCfgId(), e:GetSeatGroupIndex()
        if (want_btn == 0 or e:GetReplaceBtnId() == want_btn) and Z.InteractionMgr:CheckCondition(uuid, cfg, seat, false) then
          Z.InteractionMgr:BeginInteraction(uuid, cfg, e:GetTemplateId(), seat)
          rawset(_G, "__bb_erosion_press", "done|" .. tostring(n))
          Z.GlobalTimerMgr:StopFrameTimer(EROSION_TIMER)
          return
        end
      end
    end)
  end, 1, -1)
  return "ok"
end

function A.press_on_buff_state()
  return tostring(rawget(_G, "__bb_erosion_press") or "")
end

function A.press_on_buff_cancel()
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EROSION_TIMER) end)
  if rawget(_G, "__bb_erosion_press") == "armed" then rawset(_G, "__bb_erosion_press", "cancel") end
  return "ok"
end

function A.jump_at_state()
  return tostring(rawget(_G, "__bb_jump_at") or "") .. "|" .. tostring(rawget(_G, "__bb_jump_d") or "")
end

function A.jump_at_cancel()
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLIGHT_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER) end)
  pcall(function() Z.PlayerInputController:Jump(false) end)
  if rawget(_G, "__bb_jump_at") == "armed" then rawset(_G, "__bb_jump_at", "cancel") end
  return "ok"
end

-- 쌓인 점프 위치를 가져가고 비운다. "x,y,z;x,y,z" (없으면 "").
function A.rec_jumps_take()
  local q = rawget(_G, "__bb_rec_jumps")
  if q == nil or #q == 0 then return "" end
  rawset(_G, "__bb_rec_jumps", {})
  return table.concat(q, ";")
end

function A.rec_jumps_stop()
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(REC_TIMER) end)
  rawset(_G, "__bb_rec_jumps", nil)
  return "ok"
end

-- Text standing in a text box of our panel, found by the label in the same row: "ok|text" or "none|why".
-- Looks at every active text box once (11-17 ms), so call it on a button press, not in a loop.
local function active_of(cls)
  local out = {}
  pcall(function()
    local all = UnityEngine.Object.FindObjectsOfType(typeof(cls))
    for i = 0, all.Length - 1 do out[#out + 1] = all[i] end
  end)
  return out
end

function A.box_text(label)
  local ui, tmp = UnityEngine.UI, TMPro
  local labels, boxes = {}, {}
  for _, cls in pairs({ a = tmp and tmp.TextMeshProUGUI, b = ui.Text }) do
    for _, t in ipairs(active_of(cls)) do
      if string.find(tostring(t.text), label, 1, true) then labels[#labels + 1] = t.transform end
    end
  end
  for _, cls in pairs({ a = tmp and tmp.TMP_InputField, b = ui.InputField }) do
    for _, f in ipairs(active_of(cls)) do
      local t = f.transform
      for _ = 1, 4 do
        if t == nil then break end
        if t.name == "UGuiTextInput" then boxes[#boxes + 1] = { f, t } break end
        t = t.parent
      end
    end
  end
  for up = 1, 4 do                      -- the box closest to the label wins
    for _, b in ipairs(boxes) do
      local row = b[2]
      for _ = 1, up do row = row and row.parent end
      for _, l in ipairs(labels) do
        if row ~= nil and l:IsChildOf(row) then return "ok|" .. tostring(b[1].text) end
      end
    end
  end
  return "none|" .. #boxes .. " boxes, " .. #labels .. " labels"
end

-- "true" when the refresh guard is in place (for checks).
function A.guard_state()
  local cls = package.loaded["ui.view.fighterbtns_view"]
  return tostring(type(cls) == "table" and rawget(_G, "__bb_refresh_orig") ~= nil
    and cls.refreshAutoBattleSwitch ~= rawget(_G, "__bb_refresh_orig"))
end

-- 봇이 끝날 때 부른다. 자동전투 상태는 건드리지 않고, 화면의 새로고침만 원래대로 돌게
-- 하고, 혹시 눌린 채 남은 점프·대시 버튼을 뗀다.
function A.release()
  A.keep_auto = false
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(JUMP_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLIGHT_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(FLOW_SEQ_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EXTRA_SKILL_TIMER) end)
  pcall(function() Z.GlobalTimerMgr:StopFrameTimer(EROSION_TIMER) end)
  pcall(function() Z.PlayerInputController:Jump(false) end)
  pcall(function() Z.PlayerInputController:Rush(false) end)
  return "released"
end

-- 스킵할 수 있는 컷신/대화가 떠 있으면 스킵한다 ([F]를 길게 눌러 스킵한 것과 같다).
-- 스킵한 화면의 이름을 돌려준다. 스킵할 것이 없으면 "".
function A.skip()
  local names = Z.UIMgr:GetAllActiveViewNames()
  for name in string.gmatch(tostring(names), "[^\r\n]+") do
    local ok, done = pcall(function()
      local view = Z.UIMgr:GetView(name)
      local com = view and view.quest_task_btn_com_
      if com and com.getIsAllowSkip and com.doSkip and com:getIsAllowSkip() then
        com:doSkip()
        return true
      end
      return false
    end)
    if ok and done then return name end
  end
  return ""
end

-- 슈퍼 에너지 디저트 (가방 소모품. 먹으면 다음 극한 공간 클리어 보상이 3배).
--   아이템 1040144, 먹으면 붙는 버프 2010060 (ItemFunctionTable 의 Parameter).
-- 먹었는지는 '버프가 붙어 있는가'로 확인한다 - 게임이 버프 칸에 보여주는 그것이다.
local DESSERT_ITEM, DESSERT_BUFF = 1040144, 2010060

-- "가방에 있는 개수|효과가 켜져 있으면 1 아니면 0". 개수를 못 읽으면 -1.
function A.dessert_state()
  local count = -1
  pcall(function() count = vm("items_vm").GetItemTotalCount(DESSERT_ITEM) end)
  local on = false
  pcall(function() on = Z.BuffMgr:GetBuffData(Z.EntityMgr.PlayerUuid, DESSERT_BUFF) ~= nil end)
  return tostring(count) .. "|" .. (on and "1" or "0")
end

-- 하나 먹는다 (가방에서 고르고 '사용'을 누른 것과 같다). 먹혔는지는 dessert_state 로 확인할 것.
function A.dessert_use()
  local items = vm("items_vm")
  if items == nil then return "no vm" end
  start(function(src) items.AsyncUseItemSelectBestByConfigId(DESSERT_ITEM, src:CreateToken(), 1) end)
  return "started"
end

-- 가방에 있는 아이템 개수 (화폐 포함). 못 읽으면 -1.
function A.item_count(configId)
  local items = vm("items_vm")
  if items == nil then return "-1" end
  return tostring(items.GetItemTotalCount(configId))
end

-- 시즌 상점 목록을 서버에서 받아 둔다 (시즌 화면의 '상점' 탭을 연 것과 같다:
-- shop_vm.AsyncGetShopDataByShopType(E.EShopType.SeasonShop, token)). 결과는 season_shop_list 로 읽는다.
function A.season_shop_fetch()
  local shop = vm("shop.shop_vm")
  if shop == nil then return "no vm" end
  rawset(_G, "__bb_shop", nil)
  rawset(_G, "__bb_shop_err", nil)
  start(function(src)
    local ok, r = pcall(shop.AsyncGetShopDataByShopType, E.EShopType.SeasonShop, src:CreateToken())
    if ok then rawset(_G, "__bb_shop", r or {}) else rawset(_G, "__bb_shop_err", tostring(r)) end
  end)
  return "started"
end

-- 받아 둔 시즌 상점에서 이 화폐로 사는 상품들. "wait" = 아직 안 받음, "ERR ..." = 실패.
-- 항목은 ';' 로, 값은 '|' 로 나눈다: 상품번호|값|제한종류|더 살 수 있는 개수|이름
-- 제한종류는 E.ESeasonShopRefreshType (0 없음, 2 일간, 3 월간, 4 주간 = 화면의 '이번 주 한정'),
-- 더 살 수 있는 개수 -1 은 제한 없음.
function A.season_shop_list(currency)
  local err = rawget(_G, "__bb_shop_err")
  if err ~= nil then return "ERR " .. err end
  local data = rawget(_G, "__bb_shop")
  if data == nil then return "wait" end
  local MI = Z.TableMgr.GetTable("MallItemTableMgr")
  local IT = Z.TableMgr.GetTable("ItemTableMgr")
  local out = {}
  for _, page in ipairs(data) do
    for _, it in ipairs(page.items or {}) do
      local row = MI.GetRow(it.itemId, true)
      local cost = row and row.Cost and row.Cost[currency]
      if cost ~= nil then
        local name = ""
        local ir = IT.GetRow(row.ItemId, true)
        if ir ~= nil then name = tostring(ir.Name) end
        local kind, can = 0, -1
        for k, v in pairs(it.buyCount or {}) do
          local c = v.canBuyCount or -1
          if c >= 0 and (can < 0 or c < can) then kind, can = k, c end
        end
        out[#out + 1] = table.concat({ it.itemId, cost, kind, can, (name:gsub("[|;\n]", " ")) }, "|")
      end
    end
  end
  return table.concat(out, ";")
end

-- 시즌 상점에서 산다. 구매 창의 '구매'가 부르는 것과 같다:
-- shop_vm.AsyncShopBuyItemList({[상품번호] = {buyNum = 개수}}) (2026-11-22 재조형 결정석 1개로 확인).
-- 요청만 한다 - 샀는지는 화폐 개수로 확인한다.
function A.shop_buy(mallId, num)
  local shop = vm("shop.shop_vm")
  if shop == nil then return "no vm" end
  start(function(src) shop.AsyncShopBuyItemList({ [mallId] = { buyNum = num } }) end)
  return "started"
end

-- 보스바 아래 '다음 패턴' 예고(DBM) 중 지금 보이는 것: "이름=남은초;이름=남은초" (보스바 없으면 "").
-- 덴벨: '허식 반멸 사역=13' 이 0 이 되면 반쪽 장판 패턴이 온다 (사용자, 2026-12-01). UI 글자만 읽는다.
function A.boss_dbm()
  local v = Z.UIMgr:GetView("bossbattle")
  if not v then return "" end
  local out = {}
  for _, n in ipairs({ "binder_sub_1", "binder_sub_2", "binder_sub_3" }) do
    local ok = pcall(function()
      local d = v.uiBinder[n].node_dbm
      for i = 0, d.childCount - 1 do
        local c = d:GetChild(i)
        pcall(function()
          if c:GetComponent("CanvasGroup").alpha < 0.5 then return end
          local name = c:Find("lab_name"):GetComponent("ZTMPText").text
          local t = tostring(c:Find("lab_time"):GetComponent("ZTMPText").text)
          local m, s = string.match(t, "(%d+):(%d+)")
          local secs = m and (tonumber(m) * 60 + tonumber(s)) or -1
          out[#out + 1] = tostring(name) .. "=" .. tostring(secs)
        end)
      end
    end)
    if ok and #out > 0 then break end
  end
  return table.concat(out, ";")
end

-- 보스의 즉사 패턴 예고. 게임이 보스 옆에 '패턴 이름 + 남은 시간'으로 보여주는 것의
-- 원본 데이터다 (서버가 BossDeadlySkillCD 로 알려주고 monster_data.skillCDData 에 쌓인다).
-- "서버시각(ms)|항목;항목;..." 을 돌려준다. 항목은 "path=..,beginTime=..,duration=..,..." 꼴.
-- 표의 모양을 가정하지 않으려고 beginTime 이 들어 있는 표를 3단계까지 찾아서 전부 적는다.
function A.boss_cd()
  local now = Z.ServerTime:GetServerTime()
  local data = Z.DataMgr.Get("monster_data")
  local out = {}
  local function walk(t, path, depth)
    if type(t) ~= "table" or depth > 3 then return end
    if t.beginTime ~= nil then
      local parts = { "path=" .. path }
      for k, v in pairs(t) do
        local tv = type(v)
        if tv == "number" or tv == "string" or tv == "boolean" then
          parts[#parts + 1] = tostring(k) .. "=" .. tostring(v)
        end
      end
      out[#out + 1] = table.concat(parts, ",")
      return
    end
    for k, v in pairs(t) do
      if type(v) == "table" then walk(v, path .. "/" .. tostring(k), depth + 1) end
    end
  end
  if data ~= nil then walk(data.skillCDData, "", 0) end
  return tostring(now) .. "|" .. table.concat(out, ";")
end

-- 보스 스킬 관련 이벤트를 받아 적어둔다 (어떤 값이 언제 오는지 보려는 용도).
-- 한 번만 건다. 적힌 것은 boss_events() 가 돌려주면서 비운다.
local function watch_boss_events()
  if rawget(_G, "__bb_boss_ev") ~= nil then return end
  local log = {}
  rawset(_G, "__bb_boss_ev", log)
  local holder = {}
  for _, name in ipairs({ "BossDeadlySkillCD", "BossSkillProgress", "BossSkillEnd" }) do
    pcall(function()
      local ev = Z.ConstValue[name]
      if ev == nil then return end
      Z.EventMgr:Add(ev, function(_, ...)
        local parts = { tostring(Z.ServerTime:GetServerTime()), name }
        local n = select("#", ...)
        for i = 1, math.min(n, 8) do
          local v = select(i, ...)
          local tv = type(v)
          parts[#parts + 1] = (tv == "number" or tv == "string" or tv == "boolean") and tostring(v) or tv
        end
        if #log < 200 then log[#log + 1] = table.concat(parts, ",") end
      end, holder)
    end)
  end
end

function A.boss_events()
  watch_boss_events()
  local log = rawget(_G, "__bb_boss_ev")
  local text = table.concat(log, ";")
  for i = #log, 1, -1 do log[i] = nil end
  return text
end

-- 캐릭터가 쓰러졌을 때 '제자리 부활'(Type=4, 아이템 소모 없음)이 가능하면 바로 요청한다.
-- 요청을 보냈으면 "<reviveId>|<이름>", 아니면 빈 문자열.
function A.revive_self()
  local dvm = vm("dead_vm")
  if dvm == nil or not dvm.CheckPlayerIsDead() then return "" end
  local list = dvm.GetCurReviveIdList()
  if type(list) ~= "table" then return "" end
  local mgr = Z.TableMgr.GetTable("ReviveTableMgr")
  if mgr == nil then return "" end
  for _, id in ipairs(list) do
    local row = mgr.GetRow(id)
    if row ~= nil and row.Type == 4 then
      local consume = row.Consume
      local free = (consume == nil or #consume == 0)
      if free and dvm.CheckReviveCount(id, false) then
        start(function(src) dvm.AsyncRevive(id, src:CreateToken()) end)
        return tostring(id) .. "|" .. tostring(row.Name or "")
      end
    end
  end
  return ""
end

-- 지금 열려 있는 화면 이름들 (줄바꿈으로 구분).

-- Equipment options. An item's advanceAttr holds two EquipAttrLibTable row ids: one from the item's main lib
-- (AdvancedAttrLibId[2], the higher option) and one from its sub lib ([3], the lower one). Checked 2026-12-23.
-- A "fixed" lib gives one option only: that is what [극] items use.
-- Options are returned as FightAttr id / 10 (1111 crit, 1112 haste, 1113 luck, 1114 mastery, 1115 versatility).
local function equip_libs()
  local c = rawget(_G, "__bb_eqlib")
  if c ~= nil then return c end
  c = { row = {}, lib = {} }
  for _, r in pairs(Z.TableMgr.GetTable("EquipAttrLibTableMgr").GetDatas()) do
    local id = r.AttrLibId
    local major = math.floor(id / 1000000)
    if major == 2 or major == 3 then
      local e = r.AttrEffect[1]
      local attr = e and math.floor(e[2] / 10) or 0
      c.row[r.Id] = { id, attr }
      local l = c.lib[id] or { opts = {}, attrs = {}, n = 0 }
      c.lib[id] = l
      if not l.attrs[attr] then l.attrs[attr] = true; l.n = l.n + 1 end
      for _, p in pairs(r.AllowPart) do
        l.opts[p] = l.opts[p] or {}
        l.opts[p][attr] = true
      end
    end
  end
  rawset(_G, "__bb_eqlib", c)
  return c
end

-- Every equipment in the bag: "uuid|part|best|main|sub|name" lines (best 1 = [극]; options 0 = none).
function A.bag_equips()
  local c = equip_libs()
  local ET, IT = Z.TableMgr.GetTable("EquipTableMgr"), Z.TableMgr.GetTable("ItemTableMgr")
  local out = {}
  for uuid, it in pairs(Z.ContainerMgr.CharSerialize.itemPackage.packages[2].items) do
    local r = ET.GetRow(it.configId, true)
    if r ~= nil then
      local lib = r.AdvancedAttrLibId
      local main, sub = 0, 0
      if lib[1] == 1 then
        for k in pairs(it.equipAttr.advanceAttr) do
          local a = c.row[k]
          if a and a[1] == lib[2] then main = a[2] elseif a and a[1] == lib[3] then sub = a[2] end
        end
      end
      local l = c.lib[lib[2] or 0]
      local best = lib[1] == 1 and l and l.n == 1 and 1 or 0
      out[#out + 1] = table.concat({ tostring(uuid), r.EquipPart, best, main, sub,
        (tostring(IT.GetRow(it.configId, true).Name):gsub("[|\n]", " ")) }, "|")
    end
  end
  return table.concat(out, "\n")
end

-- Reward rows grouped by id. The tables are big, so they are walked once per game session and kept.
local function award_index()
  local c = rawget(_G, "__bb_awidx")
  if c ~= nil then return c end
  c = { pack = {}, award = {} }
  for _, r in pairs(Z.TableMgr.GetTable("AwardPackageTableMgr").GetDatas()) do
    local l = c.pack[r.PackID]
    if l == nil then l = {}; c.pack[r.PackID] = l end
    l[#l + 1] = r
  end
  for _, r in pairs(Z.TableMgr.GetTable("AwardTableMgr").GetDatas()) do
    local l = c.award[r.AwardID]
    if l == nil then l = {}; c.award[r.AwardID] = l end
    l[#l + 1] = r
  end
  rawset(_G, "__bb_awidx", c)
  return c
end

-- What equipment clearing this dungeon can give to my current class: "class" line, then "part|best|main|sub" lines.
-- master: master level (each level has its own reward row), 0 for the other difficulties.
function A.dungeon_loot(dungeonId, master)
  local pass
  if master > 0 then
    local r = Z.TableMgr.GetTable("MasterChallengeDungeonTableMgr").GetRow(dungeonId * 100 + master, true)
    pass = r and r.PassAward
  end
  if pass == nil then
    local r = Z.TableMgr.GetTable("DungeonsTableMgr").GetRow(dungeonId, true)
    pass = r and r.PassAward
  end
  if pass == nil then return "" end
  local cls = Z.VMMgr.GetVM("profession"):GetCurProfession()
  local idx, done, awards = award_index(), {}, {}
  local function pack(id, depth)
    if done[id] or depth > 3 then return end
    done[id] = true
    for _, r in ipairs(idx.pack[id] or {}) do
      for _, c in pairs(r.PackContent) do awards[c[1]] = true end
      -- packages can be replaced by others (season day conditions)
      for _, q in pairs(r.LevelUpPackage or {}) do if type(q) == "number" then pack(q, depth + 1) end end
    end
  end
  for _, p in pairs(pass) do pack(p, 1) end
  local libs, ET = equip_libs(), Z.TableMgr.GetTable("EquipTableMgr")
  local seen, out = {}, { tostring(cls) }
  for id in pairs(awards) do
    for _, w in ipairs(idx.award[id] or {}) do
      for _, g in pairs(w.GroupContent) do
        local e = ET.GetRow(g[1], true)
        local mine = false
        if e ~= nil then for _, p in pairs(e.EquipProfession) do if p == cls then mine = true end end end
        local lib = mine and e.AdvancedAttrLibId or {}
        if lib[1] == 1 and libs.lib[lib[2]] and libs.lib[lib[3]] then
          local a, b = libs.lib[lib[2]], libs.lib[lib[3]]
          for m in pairs(a.opts[e.EquipPart] or {}) do
            for s in pairs(b.opts[e.EquipPart] or {}) do
              if m ~= s then
                local line = table.concat({ e.EquipPart, a.n == 1 and 1 or 0, m, s }, "|")
                if not seen[line] then seen[line] = true; out[#out + 1] = line end
              end
            end
          end
        end
      end
    end
  end
  return table.concat(out, "\n")
end

rawset(_G, "__bb_act", A)
pcall(install_guard)
return "actions v" .. A.version
