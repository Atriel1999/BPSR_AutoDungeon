using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Text;
using HarmonyLib;
using Stellar.Abstractions.Services;

namespace Stellar.BotBridge;

/// <summary>
/// 입력 추적 (진단용, 0.7.0~). <c>GET /trace?on=1</c> 이면 게임의 입력·스킬 함수 몇 개에 Harmony 접두를 걸어,
/// 불릴 때마다 (시각, 함수, 인자)를 링 버퍼에 쌓는다. <c>GET /trace</c> 가 쌓인 것을 돌려주고 비운다.
/// <c>GET /trace?on=0</c> 이면 접두를 걷는다. 켜지 않으면 아무 일도 하지 않는다.
///
/// 왜: 덴벨 보스전의 '[~] 모두 받아낸다!'(스킬 170130) 는 Lua 쪽 슬롯·서버 요청 어디에도 안 보였다 (C# 에서만
/// 처리). 사람이 ~ 를 누를 때 어떤 C# 함수가 어떤 인자로 불리는지 보면, 그 함수를 봇이 직접 부를 수 있다.
/// </summary>
public sealed partial class Plugin
{
    private static readonly ConcurrentQueue<string> TraceLog = new();
    private static long TraceStart;
    private HarmonyLib.Harmony? _traceHarmony;
    private readonly List<string> _tracePatched = new();

    private static readonly (string Type, string Method)[] TraceTargets =
    {
        ("Panda.ZInput.PlayerInputController", "Attack"),
        ("Panda.ZInput.PlayerInputController", "FlagSkill"),
        ("Panda.ZInput.PlayerInputController", "longPressAttack"),
        ("Panda.ZInput.PlayerInputController", "processAttacks"),
        ("Panda.ZInput.PlayerInputController", "Glide"),
        ("Panda.ZGame.PlayerCtrlComp", "onInputSkill"),
        ("Panda.ZGame.PlayerCtrlComp", "onInputSkillForceUsed"),
        ("Panda.ZGame.PlayerCtrlComp", "onInputTempSkillEvent"),
        ("Panda.ZGame.PlayerCtrlComp", "onInputGlide"),
        ("Panda.ZGame.PlayerCtrlComp", "onInputFlow"),
        // 0.7.1: 모든 엔티티(보스 포함)의 스킬 단계 - 덴벨 '허식 반멸 사역'(반쪽 장판)이 언제·어느 쪽으로 오는지.
        ("Panda.ZGame.ZEntityHelper", "PlaySkillStage"),
        ("Panda.ZGame.ZSkillShow", "PlaySkillStage"),
        ("Panda.ZGame.LocalInBattleShowSystem", "playSkill"),
    };

    private static void TracePrefix(MethodBase __originalMethod, object[] __args)
    {
        try
        {
            if (TraceLog.Count > 4000) return;
            var sb = new StringBuilder(96);
            double t = (Stopwatch.GetTimestamp() - TraceStart) / (double)Stopwatch.Frequency;
            sb.Append(t.ToString("F3")).Append(' ').Append(__originalMethod.DeclaringType?.Name).Append('.')
              .Append(__originalMethod.Name).Append('(');
            for (int i = 0; i < (__args?.Length ?? 0); i++)
            {
                if (i > 0) sb.Append(", ");
                sb.Append(Describe(__args![i]));
            }
            sb.Append(')');
            TraceLog.Enqueue(sb.ToString());
        }
        catch { }
    }

    /// <summary>인자 한 개를 짧은 글로. 숫자·불리언은 그대로, 게임 객체는 형식 이름과 읽히는 정수 필드 몇 개.</summary>
    private static string Describe(object? a)
    {
        if (a == null) return "null";
        if (a is int || a is long || a is bool || a is float || a is double || a is string) return a.ToString() ?? "";
        if (a is UnityEngine.Vector3 v3) return $"({v3.x:F1},{v3.y:F1},{v3.z:F1})";
        if (a is UnityEngine.Vector2 v2) return $"({v2.x:F2},{v2.y:F2})";
        var t = a.GetType();
        var sb = new StringBuilder(t.Name);
        try
        {
            int n = 0;
            sb.Append('{');
            foreach (var p in t.GetProperties(BindingFlags.Public | BindingFlags.Instance))
            {
                if (n >= 8) break;
                if (p.GetIndexParameters().Length > 0) continue;
                var pt = p.PropertyType;
                if (pt != typeof(int) && pt != typeof(long) && pt != typeof(bool) && pt != typeof(float)) continue;
                try { sb.Append(p.Name).Append('=').Append(p.GetValue(a)).Append(' '); n++; } catch { }
            }
            sb.Append('}');
        }
        catch { }
        return sb.ToString();
    }

    private volatile int _traceWant;   // HTTP 스레드 -> 메인 스레드: 1 켜기, 2 끄기 (Harmony 는 메인 스레드에서)

    /// <summary>메인 스레드(OnUpdate)에서 부른다.</summary>
    private void TraceApply()
    {
        int want = _traceWant;
        if (want == 0) return;
        _traceWant = 0;
        try { if (want == 1) TraceInstall(); else TraceUninstall(); }
        catch (Exception ex) { _services.Log.Warning("[BotBridge] trace: " + (ex.InnerException?.Message ?? ex.Message)); }
    }

    private (int, string) Trace(IReadOnlyDictionary<string, string> q)
    {
        if (q.TryGetValue("on", out string? on))
            _traceWant = on == "1" ? 1 : 2;
        var sb = new StringBuilder(4096);
        sb.Append("{\"ok\":true,\"patched\":[");
        for (int i = 0; i < _tracePatched.Count; i++)
        {
            if (i > 0) sb.Append(',');
            sb.Append('"').Append(Esc(_tracePatched[i])).Append('"');
        }
        sb.Append("],\"calls\":[");
        bool first = true;
        while (TraceLog.TryDequeue(out string? line))
        {
            if (!first) sb.Append(',');
            first = false;
            sb.Append('"').Append(Esc(line)).Append('"');
        }
        sb.Append("]}");
        return (200, sb.ToString());
    }

    private void TraceInstall()
    {
        if (_traceHarmony != null) return;
        TraceStart = Stopwatch.GetTimestamp();
        _traceHarmony = _services.Harmony.Create("botbridge-trace");
        var pre = new HarmonyMethod(typeof(Plugin).GetMethod(nameof(TracePrefix), BindingFlags.NonPublic | BindingFlags.Static));
        foreach (var (typeName, methodName) in TraceTargets)
        {
            var type = StellarInterop.FindType(typeName);
            if (type == null) { _tracePatched.Add("!type " + typeName); continue; }
            foreach (var m in type.GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance))
            {
                if (m.Name != methodName) continue;
                try
                {
                    _traceHarmony.Patch(m, prefix: pre);
                    _tracePatched.Add(type.Name + "." + m.Name + "/" + m.GetParameters().Length);
                }
                catch (Exception ex) { _tracePatched.Add("!" + m.Name + ": " + (ex.InnerException?.Message ?? ex.Message)); }
            }
        }
        _services.Log.Info("[BotBridge] trace on: " + string.Join(", ", _tracePatched));
    }

    private void TraceUninstall()
    {
        if (_traceHarmony == null) return;
        try { _traceHarmony.UnpatchSelf(); } catch { }
        _traceHarmony = null;
        _tracePatched.Clear();
        _services.Log.Info("[BotBridge] trace off");
    }

    private static string Esc(string s) => s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", " ");
}
