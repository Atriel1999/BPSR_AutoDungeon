using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Text;
using System.Threading;
using Stellar.Abstractions.Domain;
using Stellar.Abstractions.Plugins;
using Stellar.Abstractions.Services;
using Stellar.AutoGather;   // PlayerMoveDriver (vendored, see vendor/NOTICE.md)
using UnityEngine;

namespace Stellar.BotBridge;

/// <summary>
/// Local actuator for an external bot. Listens on 127.0.0.1 (first free port in 8990..8999, so
/// several game clients can each run their own) and exposes:
///
///   GET  /ping                                   who is this (version, port, pid)
///   GET  /state                                  what the game is doing right now
///   GET  /move?x=..&amp;z=..[&amp;scale][&amp;radius][&amp;ttl]   walk toward a world position
///   GET  /stop                                   release the stick
///   GET  /enemies[?r=radius]                     monsters around: id, HP, position (Plugin.Enemies.cs)
///   POST /lua   (body = Lua code)                run code in the game's Lua state, get the result
///   GET  /resume                                 clear an in-game "stop" request
///   POST /ui/model, GET /ui/events               the in-game panel: content in, clicks out (Plugin.Panel.cs)
///
/// Movement is done by <see cref="PlayerMoveDriver"/>, which overrides the game's own move-stick
/// read. No keys are pressed, so it works with the window unfocused, and the direction is
/// converted with the real camera axes, so the bot needs no heading calibration.
///
/// <b>Threading.</b> The HTTP thread never touches the game. It swaps a command object into
/// <see cref="_cmd"/>, queues Lua jobs, and reads the last immutable <see cref="Snapshot"/>.
/// Everything that talks to the game happens in <see cref="OnUpdate"/> on the main thread.
///
/// <b>Dead-man.</b> Every /move carries a time-to-live. The bot must keep re-sending it; if the
/// bot crashes or hangs, the character stops by itself within <c>ttl</c> seconds.
///
/// <b>In-game stop.</b> The panel's stop button latches <see cref="_stopLatched"/>: movement
/// commands are ignored and /state reports <c>stop_requested</c> so the bot can shut itself
/// down. It stays latched until the bot calls /resume (it does when it starts) or the player
/// releases it in the panel.
/// </summary>
public sealed partial class Plugin : IStellarPlugin
{
    public string Name => "AutoDungeon";

    internal const int FirstPort = 8990;     // StarResonanceAPI uses 8989
    internal const int PortCount = 10;
    private const string Version = "0.8.1";

    private readonly IPluginServices _services;
    private readonly PlayerMoveDriver _driver;
    private readonly BridgeServer? _server;
    private readonly int _pid = Environment.ProcessId;

    private MoveCommand? _cmd;               // written by the HTTP thread, consumed on the main thread
    private StickCommand? _stick;            // same, raw camera-relative stick (/stick)
    private Snapshot? _state;                // written on the main thread, read by the HTTP thread
    private long _lastRequestTicks;          // HTTP thread -> main thread: "someone is listening"
    private long _seq;
    private volatile bool _stopLatched;
    private readonly ConcurrentQueue<LuaJob> _luaJobs = new();
    private long _luaSeq;

    // main thread only
    private bool _driving;
    private bool _installed;
    private long _nextInstallRetry;
    private bool _loggedUpdateError;

    public Plugin(IPluginServices services)
    {
        _services = services;
        _driver = new PlayerMoveDriver(services);

        // First free port wins. A second game client takes the next one, and the bot tells
        // them apart by the pid in /ping.
        string? lastError = null;
        for (int i = 0; i < PortCount && _server == null; i++)
        {
            var candidate = new BridgeServer(FirstPort + i, Handle);
            if (candidate.Start()) _server = candidate;
            else lastError = candidate.StartError;
        }

        _services.Framework.Update += OnUpdate;
        // The panel is built from OnUpdate, once the game language is known (Plugin.Ui.cs).

        if (_server != null)
            _services.Log.Info($"[BotBridge] v{Version} listening on 127.0.0.1:{_server.Port} (pid {_pid})");
        else
            _services.Log.Warning($"[BotBridge] no free port in {FirstPort}..{FirstPort + PortCount - 1}: {lastError}");
    }

    public void Dispose()
    {
        try { _services.Framework.Update -= OnUpdate; } catch { }
        DisposeUi();
        _server?.Dispose();
        try { _driver.Uninstall(this); } catch { }
    }

    // ── main thread ──────────────────────────────────────────────────────────

    private void OnUpdate(float dt)
    {
        try
        {
            RunLuaJobs();
            RunEnemyJobs();
            TraceApply();

            long now = Stopwatch.GetTimestamp();
            try { TickUi(now); } catch { }          // the panel must never break the bridge

            // Raw stick (/stick) wins over /move while it lasts.
            StickCommand? stick = Volatile.Read(ref _stick);
            if (stick != null && (now >= stick.ExpiresAt || _stopLatched))
            {
                Interlocked.CompareExchange(ref _stick, null, stick);
                stick = null;
            }
            MoveCommand? cmd = stick != null ? null : Volatile.Read(ref _cmd);

            // Idle (no command, nobody polling) -> do nothing at all this frame.
            bool watched = now - Volatile.Read(ref _lastRequestTicks) < 2 * Stopwatch.Frequency;
            if (cmd == null && stick == null && !watched)
            {
                if (_driving) { _driver.Stop(this); _driving = false; }
                return;
            }

            if (cmd != null && (now >= cmd.ExpiresAt || _stopLatched))
            {
                // Clear only if the HTTP thread has not already replaced it with a fresh one.
                Interlocked.CompareExchange(ref _cmd, null, cmd);
                cmd = null;
            }

            bool inWorld = false;
            string phase = "?";
            try { var p = _services.ClientState.Phase; phase = p.ToString(); inWorld = p == GamePhase.World; } catch { }

            bool hasPos = TryGetLocal(out float x, out float y, out float z, out float yaw);

            bool arrived = false;
            bool driving = false;
            float dist = -1f;
            if (stick != null && inWorld)
            {
                EnsureInstalled(now);
                driving = _driver.TryDriveStick(this, new Vector2(stick.X, stick.Y));
            }
            else if (cmd != null && hasPos && inWorld)
            {
                float dx = cmd.X - x, dz = cmd.Z - z;
                dist = Mathf.Sqrt(dx * dx + dz * dz);
                if (dist <= cmd.Radius) arrived = true;
                else
                {
                    EnsureInstalled(now);
                    // Same height as the player: the driver flattens to XZ anyway, this just keeps
                    // the vector well-formed.
                    driving = _driver.TryDrive(this, new Vector3(x, y, z), new Vector3(cmd.X, y, cmd.Z), cmd.Scale);
                }
            }
            if (!driving && _driving) _driver.Stop(this);
            _driving = driving;

            Volatile.Write(ref _state, Capture(now, phase, inWorld, hasPos, x, y, z, yaw,
                                               cmd, driving, arrived, dist));
        }
        catch (Exception ex)
        {
            // Never let this throw into the framework tick. Stop moving and say why, once.
            try { if (_driving) { _driver.Stop(this); _driving = false; } } catch { }
            if (_loggedUpdateError) return;
            _loggedUpdateError = true;
            _services.Log.Warning("[BotBridge] update error: " + (ex.InnerException?.Message ?? ex.Message));
        }
    }

    /// <summary>
    /// Runs queued Lua on the main thread (the game's Lua stack is not thread-safe) and hands the
    /// result back to the HTTP thread that is waiting on the job.
    /// </summary>
    private void RunLuaJobs()
    {
        // A few per frame at most: a client hammering /lua must not turn into a frame hitch.
        for (int budget = 4; budget > 0 && _luaJobs.TryDequeue(out LuaJob? job); budget--)
        {
            try
            {
                ILua lua = _services.Lua;
                if (!lua.Ready)
                {
                    job.Error = "the game's Lua state is not ready yet (log in first)";
                }
                else
                {
                    lua.DoString(LuaChunk.Wrap(job.Code, job.Id));
                    // If the id is not ours the chunk never ran, and __bb_ok / __bb_res would be
                    // leftovers from an earlier job.
                    if (!lua.TryReadGlobalNumber(LuaChunk.IdGlobal, out double ran) || (long)ran != job.Id)
                    {
                        job.Error = "the chunk did not run";
                    }
                    else
                    {
                        job.LuaOk = lua.TryReadGlobalBool(LuaChunk.OkGlobal, out bool ok) && ok;
                        job.Result = lua.ReadGlobalString(LuaChunk.ResultGlobal);
                    }
                }
            }
            catch (Exception ex)
            {
                job.Error = ex.InnerException?.Message ?? ex.Message;
            }
            job.Done.Set();
        }
    }

    private void EnsureInstalled(long now)
    {
        if (_installed && _driver.InjectPath != "none") return;
        if (now < _nextInstallRetry) return;                 // a failed install logs a warning; do not spam it
        _nextInstallRetry = now + 5 * Stopwatch.Frequency;
        _driver.Install(this);                               // idempotent; retries the patch if it failed before
        _installed = true;
        _services.Log.Info("[BotBridge] move inject path = " + _driver.InjectPath);
    }

    /// <summary>
    /// Live transform of the local player. Prefers the entity manager (exact, per-frame, has facing);
    /// falls back to the framework player-state position.
    /// </summary>
    private bool TryGetLocal(out float x, out float y, out float z, out float yaw)
    {
        x = y = z = 0f; yaw = float.NaN;
        try
        {
            EntityId id = _services.CombatSnapshot.LocalEntityId;
            if (!id.IsNone && _services.EntityTransforms.TryGetTransform(id, out Position3D p, out float deg))
            {
                x = p.X; y = p.Y; z = p.Z; yaw = deg;
                return true;
            }
        }
        catch { }
        try
        {
            if (_services.PlayerState.IsAvailable)
            {
                Position3D p = _services.PlayerState.Position;
                if (p.X != 0f || p.Y != 0f || p.Z != 0f) { x = p.X; y = p.Y; z = p.Z; return true; }
            }
        }
        catch { }
        return false;
    }

    private Snapshot Capture(long now, string phase, bool inWorld, bool hasPos,
                             float x, float y, float z, float yaw,
                             MoveCommand? cmd, bool driving, bool arrived, float dist)
    {
        var s = new Snapshot
        {
            CapturedAt = now, Phase = phase, InWorld = inWorld,
            HasPos = hasPos, X = x, Y = y, Z = z, Yaw = yaw,
            Driving = driving, Arrived = arrived, Dist = dist,
            CmdSeq = cmd?.Seq ?? 0, Inject = _driver.InjectPath,
            Port = _server?.Port ?? 0, Pid = _pid, StopRequested = _stopLatched,
        };
        // Each of these is a separate game read; one failing must not blank the rest.
        try { s.Ui = (int)_services.ClientState.UiState; } catch { }
        try { s.Scene = _services.ClientState.CurrentSceneName; } catch { }
        try { s.InCombat = _services.CombatState.LocalPlayerInCombat ? 1 : 0; } catch { }
        try
        {
            IPlayerState ps = _services.PlayerState;
            s.Hp = ps.Health; s.MaxHp = ps.MaxHealth;
            s.CharName = ps.Name; s.CharId = ps.CharId;
        }
        catch { }
        try
        {
            // Party role decides the bot's whole flow: only the leader can queue for the dungeon
            // and press start inside it; a member just confirms and follows.
            IPartySnapshot party = _services.PartySnapshot;
            if (party.IsAvailable)
            {
                s.InParty = party.IsInParty ? 1 : 0;
                s.IsLeader = party.IsLeader ? 1 : 0;
                s.LeaderCharId = party.LeaderCharId;
                if (party.IsInParty) s.Party = PartyJson(_services.PartyRoster.Members);
            }
        }
        catch { }
        try
        {
            IDungeonState d = _services.Dungeon;
            s.DungeonFlow = d.CurrentFlowState.ToString();
            s.DungeonOutcome = d.LastOutcome.ToString();
            s.DungeonDefeated = d.LastDefeatedCount;
            s.DungeonDifficulty = d.CurrentDifficulty;
            s.DungeonRunId = d.CurrentRunId;
        }
        catch { }
        return s;
    }

    // ── HTTP thread ──────────────────────────────────────────────────────────

    private (int, string) Handle(string path, IReadOnlyDictionary<string, string> q, string body)
    {
        long now = Stopwatch.GetTimestamp();
        Volatile.Write(ref _lastRequestTicks, now);

        switch (path)
        {
            case "/ping":
                return (200, "{\"ok\":true,\"name\":\"botbridge\",\"version\":\"" + Version + "\""
                           + ",\"port\":" + (_server?.Port ?? 0) + ",\"pid\":" + _pid + "}");

            case "/state":
                return (200, StateJson(now));

            case "/stop":
                Volatile.Write(ref _cmd, null);
                Volatile.Write(ref _stick, null);
                return (200, StateJson(now));

            case "/resume":
                _stopLatched = false;
                return (200, StateJson(now));

            case "/move":
                if (!TryFloat(q, "x", out float x) || !TryFloat(q, "z", out float z))
                    return (400, "{\"ok\":false,\"error\":\"x and z are required\"}");
                // Stop was pressed in game: accept the request (so the bot is not told the bridge
                // is broken) but do not move. The reply carries stop_requested.
                if (_stopLatched) return (200, StateJson(now));
                float scale  = Clamp(TryFloat(q, "scale",  out float sc) ? sc : 1f,   0.1f,  1f);
                float radius = Clamp(TryFloat(q, "radius", out float r)  ? r  : 0.3f, 0.05f, 50f);
                float ttl    = Clamp(TryFloat(q, "ttl",    out float t)  ? t  : 0.6f, 0.1f,  5f);
                Volatile.Write(ref _cmd, new MoveCommand
                {
                    X = x, Z = z, Scale = scale, Radius = radius,
                    ExpiresAt = now + (long)(ttl * Stopwatch.Frequency),
                    Seq = Interlocked.Increment(ref _seq),
                });
                return (200, StateJson(now));

            case "/stick":
                // 카메라 기준 스틱 값 그대로 (x: 오른쪽, y: 앞). 키보드 W = x 0, y 1. ttl 초 동안.
                if (!TryFloat(q, "x", out float sx) || !TryFloat(q, "y", out float sy))
                    return (400, "{\"ok\":false,\"error\":\"x and y are required\"}");
                if (_stopLatched) return (200, StateJson(now));
                float sttl = Clamp(TryFloat(q, "ttl", out float st) ? st : 0.6f, 0.1f, 5f);
                Volatile.Write(ref _stick, new StickCommand
                {
                    X = Clamp(sx, -1f, 1f), Y = Clamp(sy, -1f, 1f),
                    ExpiresAt = now + (long)(sttl * Stopwatch.Frequency),
                });
                return (200, StateJson(now));

            case "/trace":
                return Trace(q);

            case "/enemies":
                return Enemies(q);

            case "/ui/model":
                return UiSetModel(body);

            case "/ui/events":
                return UiDrainEvents();

            case "/lua":
                return RunLua(body.Length > 0 ? body : (q.TryGetValue("code", out string? c) ? c : ""));

            default:
                return (404, "{\"ok\":false,\"error\":\"unknown path\"}");
        }
    }

    /// <summary>Queues the code for the main thread and waits (briefly) for it to run.</summary>
    private (int, string) RunLua(string code)
    {
        if (string.IsNullOrWhiteSpace(code))
            return (400, "{\"ok\":false,\"error\":\"no code (POST it as the body)\"}");

        var job = new LuaJob { Code = code, Id = Interlocked.Increment(ref _luaSeq) };
        _luaJobs.Enqueue(job);
        if (!job.Done.Wait(3000))
            return (200, "{\"ok\":false,\"error\":\"the game did not run the code within 3s (loading screen?)\"}");

        var sb = new StringBuilder(256);
        if (job.Error != null)
        {
            sb.Append("{\"ok\":false");
            Json.Str(sb, "error", job.Error);
        }
        else
        {
            sb.Append("{\"ok\":true");
            Json.Bool(sb, "lua_ok", job.LuaOk);
            Json.Str(sb, "result", job.Result);
        }
        sb.Append('}');
        return (200, sb.ToString());
    }

    /// <summary>Party members as a JSON array (who, where, which scene).</summary>
    private static string PartyJson(IReadOnlyList<PartyMember> members)
    {
        var sb = new StringBuilder(96 * members.Count + 2);
        sb.Append('[');
        for (int i = 0; i < members.Count; i++)
        {
            PartyMember m = members[i];
            if (i > 0) sb.Append(',');
            sb.Append("{\"char_id\":").Append(m.CharId);
            Json.Str(sb, "name", m.Name);
            Json.Bool(sb, "self", m.IsSelf);
            Json.Bool(sb, "online", m.IsOnline);
            sb.Append(",\"scene\":").Append(m.SceneId);
            Json.Num(sb, "x", m.Position.X); Json.Num(sb, "y", m.Position.Y); Json.Num(sb, "z", m.Position.Z);
            sb.Append('}');
        }
        sb.Append(']');
        return sb.ToString();
    }

    private string StateJson(long now)
    {
        Snapshot? s = Volatile.Read(ref _state);
        if (s == null) return "{\"ok\":true,\"ready\":false,\"stop_requested\":" + (_stopLatched ? "true" : "false") + "}";
        return s.ToJson(now, _server?.Errors ?? 0, _stopLatched);
    }

    private static bool TryFloat(IReadOnlyDictionary<string, string> q, string key, out float value)
    {
        value = 0f;
        return q.TryGetValue(key, out string? raw)
            && float.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out value)
            && !float.IsNaN(value) && !float.IsInfinity(value);
    }

    private static float Clamp(float v, float lo, float hi) => v < lo ? lo : (v > hi ? hi : v);

    // ── data ─────────────────────────────────────────────────────────────────

    private sealed class MoveCommand
    {
        public float X, Z, Scale, Radius;
        public long ExpiresAt;      // Stopwatch ticks
        public long Seq;
    }

    /// <summary>카메라 기준 스틱 값 그대로 (0.7.0~, /stick). 있으면 /move 보다 먼저 쓴다.</summary>
    private sealed class StickCommand
    {
        public float X, Y;
        public long ExpiresAt;
    }

    private sealed class LuaJob
    {
        public string Code = "";
        public long Id;
        public readonly ManualResetEventSlim Done = new(false);
        public bool LuaOk;
        public string? Result;
        public string? Error;       // set when the code could not be run at all
    }

    /// <summary>One frame of game state. Filled on the main thread, then never mutated.</summary>
    private sealed class Snapshot
    {
        public long CapturedAt;
        public string Phase = "?";
        public bool InWorld, HasPos, Driving, Arrived, StopRequested;
        public float X, Y, Z, Yaw, Dist;
        public long CmdSeq;
        public string Inject = "none";
        public int Port, Pid;
        public int Ui = -1;
        public string? Scene;
        public int InCombat = -1;            // -1 unknown, 0 no, 1 yes
        public int Hp = -1, MaxHp = -1;
        public string? CharName;
        public long CharId;
        public int InParty = -1, IsLeader = -1;   // -1 unknown, 0 no, 1 yes
        public long LeaderCharId;
        public string? Party;                    // pre-rendered JSON array of members, or null
        public string? DungeonFlow, DungeonOutcome;
        public int DungeonDefeated = -1, DungeonDifficulty = -1;
        public long DungeonRunId = -1;

        private static string Tri(int v) => v < 0 ? "null" : (v == 1 ? "true" : "false");

        /// <param name="stopLatched">Read live rather than from the snapshot: a stop pressed
        /// while nobody was polling must show up on the very next request.</param>
        public string ToJson(long now, int serverErrors, bool stopLatched)
        {
            var sb = new StringBuilder(640);
            sb.Append("{\"ok\":true,\"ready\":true");
            sb.Append(",\"age_ms\":").Append((now - CapturedAt) * 1000 / Stopwatch.Frequency);
            sb.Append(",\"port\":").Append(Port).Append(",\"pid\":").Append(Pid);
            Json.Bool(sb, "stop_requested", stopLatched);
            Json.Str(sb, "phase", Phase);
            Json.Bool(sb, "in_world", InWorld);
            Json.Bool(sb, "has_pos", HasPos);
            Json.Num(sb, "x", X); Json.Num(sb, "y", Y); Json.Num(sb, "z", Z); Json.Num(sb, "yaw", Yaw);
            Json.Bool(sb, "driving", Driving);
            Json.Bool(sb, "arrived", Arrived);
            Json.Num(sb, "dist", Dist);
            sb.Append(",\"cmd_seq\":").Append(CmdSeq);
            Json.Str(sb, "inject", Inject);
            sb.Append(",\"ui\":").Append(Ui);
            // Decoded GameUIState flags the bot actually branches on (see Stellar GameUIState).
            Json.Bool(sb, "ui_loading",  Ui >= 0 && (Ui & (1 << 6)) != 0);
            Json.Bool(sb, "ui_cutscene", Ui >= 0 && (Ui & (1 << 5)) != 0);
            Json.Bool(sb, "ui_dialogue", Ui >= 0 && (Ui & (1 << 4)) != 0);
            Json.Bool(sb, "ui_popup",    Ui >= 0 && (Ui & (1 << 8)) != 0);
            Json.Bool(sb, "ui_menu",     Ui >= 0 && (Ui & ((1 << 1) | (1 << 2))) != 0);
            Json.Str(sb, "scene", Scene);
            sb.Append(",\"in_combat\":").Append(Tri(InCombat));
            sb.Append(",\"hp\":").Append(Hp).Append(",\"max_hp\":").Append(MaxHp);
            Json.Str(sb, "char_name", CharName);
            sb.Append(",\"char_id\":").Append(CharId);
            sb.Append(",\"in_party\":").Append(Tri(InParty));
            sb.Append(",\"is_leader\":").Append(Tri(IsLeader));
            sb.Append(",\"leader_char_id\":").Append(LeaderCharId);
            sb.Append(",\"party\":").Append(Party ?? "[]");
            Json.Str(sb, "dungeon_flow", DungeonFlow);
            Json.Str(sb, "dungeon_outcome", DungeonOutcome);
            sb.Append(",\"dungeon_defeated\":").Append(DungeonDefeated);
            sb.Append(",\"dungeon_difficulty\":").Append(DungeonDifficulty);
            sb.Append(",\"dungeon_run_id\":").Append(DungeonRunId);
            sb.Append(",\"server_errors\":").Append(serverErrors);
            sb.Append('}');
            return sb.ToString();
        }
    }
}

/// <summary>Just enough JSON writing for flat objects. Each call appends <c>,"key":value</c>.</summary>
internal static class Json
{
    internal static void Bool(StringBuilder sb, string k, bool v) =>
        sb.Append(",\"").Append(k).Append("\":").Append(v ? "true" : "false");

    internal static void Num(StringBuilder sb, string k, float v)
    {
        sb.Append(",\"").Append(k).Append("\":");
        // NaN / Infinity are not JSON.
        if (float.IsNaN(v) || float.IsInfinity(v)) sb.Append("null");
        else sb.Append(v.ToString("0.###", CultureInfo.InvariantCulture));
    }

    internal static void Str(StringBuilder sb, string k, string? v)
    {
        sb.Append(",\"").Append(k).Append("\":");
        if (v == null) { sb.Append("null"); return; }
        sb.Append('"');
        foreach (char c in v)
        {
            if (c == '"' || c == '\\') sb.Append('\\').Append(c);
            else if (c == '\n') sb.Append("\\n");
            else if (c == '\r') sb.Append("\\r");
            else if (c == '\t') sb.Append("\\t");
            else if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
            else sb.Append(c);
        }
        sb.Append('"');
    }
}
