using System;
using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Threading;
using Stellar.Abstractions.Domain;

namespace Stellar.BotBridge;

// Starts the bot program (the Python side that owns the panel's content and drives the dungeon
// runs) from inside the game, so the player does not have to launch anything by hand.
//
// Where the bot lives is not known to the plugin - it is whatever folder the player copied the
// project to. install_plugin writes that down next to this DLL as agent.json:
//
//     {"python": "C:\\...\\python.exe", "args": "-m bpsr_runner.agent", "cwd": "C:\\...\\BPSRDungeonBot"}
//
// The bot is started without a window, told which port this client listens on and which process
// started it (it exits by itself when the game is gone), and it writes its own log file
// (logs/agent_<port>.log in the project folder) since nobody is looking at a console.
//
// Automatic start is tried a few times per session only. If Python is missing or the bot crashes
// on start, retrying forever would just spawn processes; the panel then shows why and offers a
// button.
public sealed partial class Plugin
{
    private const int AgentAutoTries = 3;

    private Process? _agentProc;
    private volatile string _agentNote = "";
    private volatile bool _agentStarting;
    private int _agentTries;                // main thread only
    private long _agentNextAuto;            // main thread only
    private long _agentWorldSince;          // main thread only

    private static string AgentConfigPath()
    {
        try
        {
            string? dir = Path.GetDirectoryName(typeof(Plugin).Assembly.Location);
            if (!string.IsNullOrEmpty(dir))
            {
                string p = Path.Combine(dir, "agent.json");
                if (File.Exists(p)) return p;
            }
        }
        catch { }
        try
        {
            // Fallback for a plugin loaded from memory: <game>\stellar\plugins\botbridge\agent.json
            string? exe = Process.GetCurrentProcess().MainModule?.FileName;
            string? game = exe != null ? Path.GetDirectoryName(exe) : null;
            if (game != null) return Path.Combine(game, "stellar", "plugins", "botbridge", "agent.json");
        }
        catch { }
        return "agent.json";
    }

    /// <summary>Called every frame once the panel exists. Starts the bot when nobody is connected.</summary>
    private void TickAgent(long now)
    {
        if (AgentConnected())
        {
            _agentTries = 0;
            if (_agentNote.Length > 0) _agentNote = "";
            return;
        }
        bool inWorld = false;
        try { inWorld = _services.ClientState.Phase == GamePhase.World; } catch { }
        if (!inWorld) { _agentWorldSince = 0; return; }
        if (_agentWorldSince == 0) _agentWorldSince = now;
        // Give a bot that is already running (started by hand, or still alive from before a
        // reconnect) a few seconds to find us before starting another one.
        if (now - _agentWorldSince < 5 * Stopwatch.Frequency) return;
        if (_agentStarting || now < _agentNextAuto || _agentTries >= AgentAutoTries) return;
        _agentTries++;
        _agentNextAuto = now + 20 * Stopwatch.Frequency;
        StartAgent();
    }

    /// <summary>The button in the panel: try again regardless of how many automatic tries failed.</summary>
    private void StartAgentManually()
    {
        _agentTries = 0;
        _agentNextAuto = Stopwatch.GetTimestamp() + 20 * Stopwatch.Frequency;
        StartAgent();
    }

    private void StartAgent()
    {
        if (_agentStarting) return;
        _agentStarting = true;
        _agentNote = "봇 프로그램을 켜는 중...";
        int port = _server?.Port ?? 0;
        int pid = _pid;
        // Off the main thread: starting a process can take a moment and must not hitch a frame.
        ThreadPool.QueueUserWorkItem(_ =>
        {
            try
            {
                string path = AgentConfigPath();
                if (!File.Exists(path))
                {
                    _agentNote = "봇 프로그램의 위치를 모릅니다. 봇 폴더의 install_plugin.bat 을 한 번 실행하세요.";
                    return;
                }
                string python, args, cwd;
                using (JsonDocument doc = JsonDocument.Parse(File.ReadAllText(path)))
                {
                    JsonElement r = doc.RootElement;
                    python = Str(r, "python");
                    args = Str(r, "args", "-m bpsr_runner.agent");
                    cwd = Str(r, "cwd");
                }
                if (python.Length == 0 || cwd.Length == 0 || !Directory.Exists(cwd))
                {
                    _agentNote = "봇 폴더를 찾지 못했습니다 (" + cwd + "). 폴더를 옮겼다면 install_plugin.bat 을 다시 실행하세요.";
                    return;
                }

                try { if (_agentProc != null && !_agentProc.HasExited) _agentProc.Kill(true); } catch { }

                var psi = new ProcessStartInfo
                {
                    FileName = python,
                    Arguments = args + " --port " + port + " --parent " + pid,
                    WorkingDirectory = cwd,
                    CreateNoWindow = true,
                    UseShellExecute = false,
                };
                _agentProc = Process.Start(psi);
                _agentNote = "봇 프로그램을 켰습니다. 연결을 기다리는 중...";
                _services.Log.Info("[BotBridge] started the bot: " + python + " " + psi.Arguments + " (cwd " + cwd + ")");
            }
            catch (Exception ex)
            {
                _agentNote = "봇 프로그램을 켜지 못했습니다: " + (ex.InnerException?.Message ?? ex.Message);
                _services.Log.Warning("[BotBridge] could not start the bot: " + (ex.InnerException?.Message ?? ex.Message));
            }
            finally { _agentStarting = false; }
        });
    }

    private void StopAgent()
    {
        try { if (_agentProc != null && !_agentProc.HasExited) _agentProc.Kill(true); } catch { }
        _agentProc = null;
    }

    private string AgentNoteText()
    {
        // Started but already gone: Python is there, the bot itself failed (a missing package,
        // a second copy already running, ...). Its log says why.
        try
        {
            Process? p = _agentProc;
            if (p != null && !_agentStarting && p.HasExited)
                return "봇 프로그램이 켜지자마자 꺼졌습니다 (종료 코드 " + p.ExitCode
                     + "). 봇 폴더의 logs 폴더에 있는 agent 로그를 보세요.";
        }
        catch { }
        string note = _agentNote;
        if (note.Length > 0) return note;
        return "봇 프로그램이 곧 자동으로 켜집니다.";
    }
}
