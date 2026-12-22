using System;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Threading;
using Il2CppInterop.Runtime.InteropTypes;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using Stellar.Abstractions.Domain;
using Stellar.Abstractions.Services;
using UnityEngine;

namespace Stellar.BotBridge;

// The in-game window and its launcher tile. What the window shows is in Plugin.Panel.cs.
//
// Every label is a lambda the framework re-evaluates while the window is open, so nothing here
// needs to be pushed from OnUpdate. The lambdas only read fields that are safe to read from the
// main thread (volatile / Volatile.Read).
//
// Name and icon. The player sees this as "AutoDungeon" ("오토던전" when the GAME is set to
// Korean — the framework's own language list has no Korean, so its localization service cannot
// be used for this). The tile icon is the monster-head button the game draws next to the minimap
// inside dungeons; it is read out of the game's own atlas the first time and cached as a PNG.
public sealed partial class Plugin
{
    private const string NameEn = "AutoDungeon";
    private const string NameKo = "오토던전";

    // The game's "monsters and affixes" minimap button (Z.Global.AffixBtnIcons, play type 0).
    private const string IconPath = "ui/atlas/mainui/planetmemory/planetmemory_btn_monster_off";
    private const string IconCacheFile = "launcher_icon_v1.png";

    private IWindowControl? _window;
    private IWindowControl? _winControl;     // waypoint storage window (Plugin.Panel.cs BuildWin)
    private IWindowControl? _shopControl;    // seal shop order window
    private IWindowControl? _notesControl;   // patch notes window
    private IDisposable? _launcherEntry;

    // main thread only
    private bool _uiBuilt;
    private bool _korean;
    private long _uiFirstTick;
    private byte[]? _iconPng;
    private bool _iconDone;                 // have an icon, or gave up for this session
    private int _iconTries;
    private long _iconNextTry;

    private string DisplayName() => _korean ? NameKo : NameEn;

    /// <summary>
    /// Called every frame from OnUpdate. Builds the panel once the game language is known (the
    /// window title is fixed at registration, so it cannot be registered earlier), then fetches
    /// the tile icon in the background.
    /// </summary>
    private void TickUi(long now)
    {
        if (!_uiBuilt)
        {
            // Nothing to show before the character is in the world, and the language cannot
            // be read before login anyway. (The wait below used to start at game boot, so
            // sitting on the title screen for 30 seconds was enough to give up on the game's
            // language and come up in English on a Korean client.)
            bool world = false;
            try { world = _services.ClientState.Phase == GamePhase.World; } catch { }
            if (!world) { _uiFirstTick = 0; return; }
            if (_uiFirstTick == 0) _uiFirstTick = now;
            if (now < _iconNextTry) return;                         // ask twice a second, not every frame
            _iconNextTry = now + Stopwatch.Frequency / 2;
            bool? korean = ReadGameLanguageIsKorean();
            // If the game will not tell us even in the world, do not hold the panel hostage:
            // after a while fall back to the Windows display language.
            if (korean == null && now - _uiFirstTick < 15 * Stopwatch.Frequency) return;
            _korean = korean ?? WindowsIsKorean();
            _uiBuilt = true;
            try { _iconPng = _services.Data.Read(IconCacheFile); } catch { }
            if (_iconPng != null && _iconPng.Length < 64) _iconPng = null;
            _iconDone = _iconPng != null;
            _iconNextTry = 0;
            BuildUi();
            return;
        }

        TickAgent(now);

        if (_iconDone || now < _iconNextTry) return;
        _iconNextTry = now + Stopwatch.Frequency / 2;
        bool inWorld = false;
        try { inWorld = _services.ClientState.Phase == GamePhase.World; } catch { }
        if (!inWorld) return;
        if (++_iconTries > 120) { _iconDone = true; return; }       // a minute of trying is enough

        try
        {
            object? handle = _services.GameAssets.LoadByPath(IconPath, out UvRect uv);
            if (handle == null) return;                             // still loading (or failed): try again
            byte[]? png = EncodeIcon(handle, uv);
            if (png == null) return;
            _iconPng = png;
            _iconDone = true;
            try { _services.Data.Write(IconCacheFile, png); } catch { }
            RegisterLauncher();                                     // swap the tile for one with the icon
            _services.Log.Info("[BotBridge] launcher icon ready (" + png.Length + " bytes)");
        }
        catch (Exception ex)
        {
            _iconDone = true;                                       // never retry something that throws
            _services.Log.Warning("[BotBridge] launcher icon unavailable: " + (ex.InnerException?.Message ?? ex.Message));
        }
    }

    /// <summary>Last resort when the game never tells us. Inside the game process the "current"
    /// culture can be the invariant one, so the installed Windows language is checked too.</summary>
    private static bool WindowsIsKorean()
    {
        try
        {
            return CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "ko"
                || CultureInfo.InstalledUICulture.TwoLetterISOLanguageName == "ko"
                || CultureInfo.CurrentCulture.TwoLetterISOLanguageName == "ko";
        }
        catch { return false; }
    }

    /// <summary>true / false once the game can tell us, null while its Lua is not up yet.</summary>
    private bool? ReadGameLanguageIsKorean()
    {
        try
        {
            ILua lua = _services.Lua;
            if (!lua.Ready) return null;
            lua.DoString("rawset(_G, '__bb_lang', '') pcall(function() rawset(_G, '__bb_lang', "
                         + "tostring(Z.LocalizationMgr:GetCurrentLanguageType())) end)");
            string? lang = lua.ReadGlobalString("__bb_lang");
            if (string.IsNullOrEmpty(lang)) return null;
            return lang.IndexOf("korea", StringComparison.OrdinalIgnoreCase) >= 0;
        }
        catch { return null; }
    }

    /// <summary>
    /// Cuts one sprite out of a (non-readable, compressed) atlas texture and returns it as PNG
    /// bytes. Kept in its own non-inlined method so that a Unity call missing from this game
    /// build surfaces as an exception in the caller instead of taking TickUi down with it.
    /// </summary>
    [MethodImpl(MethodImplOptions.NoInlining)]
    private static byte[]? EncodeIcon(object handle, UvRect uv)
    {
        Texture? src = handle as Texture ?? (handle as Il2CppObjectBase)?.TryCast<Texture>();
        if (src == null) return null;
        int tw = src.width, th = src.height;
        if (tw <= 0 || th <= 0) return null;

        int w = Mathf.RoundToInt(uv.W * tw), h = Mathf.RoundToInt(uv.H * th);
        // A full-texture rect on a big texture means "the sprite inside the atlas is not resolved
        // yet". Encoding that would produce a tile showing the whole atlas.
        if (w <= 0 || h <= 0 || w > 512 || h > 512) return null;

        RenderTexture rt = RenderTexture.GetTemporary(w, h, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
        RenderTexture previous = RenderTexture.active;
        Texture2D? copy = null;
        try
        {
            Graphics.Blit(src, rt, new Vector2(uv.W, uv.H), new Vector2(uv.X, uv.Y));
            RenderTexture.active = rt;
            copy = new Texture2D(w, h, TextureFormat.RGBA32, false);
            copy.ReadPixels(new Rect(0f, 0f, w, h), 0, 0);
            copy.Apply();
            Il2CppStructArray<byte> png = ImageConversion.EncodeToPNG(copy);
            if (png == null || png.Length < 64) return null;
            var bytes = new byte[png.Length];
            for (int i = 0; i < bytes.Length; i++) bytes[i] = png[i];
            return bytes;
        }
        finally
        {
            RenderTexture.active = previous;
            RenderTexture.ReleaseTemporary(rt);
            if (copy != null) UnityEngine.Object.Destroy(copy);
        }
    }

    private void BuildUi()
    {
        // The UI is a convenience. If the toolkit changed under us, the bridge itself must
        // still come up.
        try
        {
            _window = _services.Windows.Register(new WindowRegistration(
                Spec: new WindowSpec(
                    Id:          "autodungeon.main",    // new id: the old one remembered a narrower window
                    Title:       DisplayName(),
                    DefaultRect: new WindowRect(_services.Framework.ScreenWidth - (PanelWidth + 20f), 120f, PanelWidth, 0f),
                    Category:    WindowCategory.Tools,
                    Style:       WindowPanelStyle.GlassMenu)
                { Draggable = true, Closable = true, StartVisible = false,
                  // Only while in the world and never over a loading screen.
                  ShouldRender = () => _services.ClientState.Phase == GamePhase.World
                                       && (_services.ClientState.UiState & GameUIState.Loading) == 0 },
                Root: BuildPanel(),
                OnClose: () => _window?.SetVisible(false)));

            _winControl = _services.Windows.Register(new WindowRegistration(
                Spec: new WindowSpec(
                    Id:          "autodungeon.list",
                    Title:       "웨이포인트 저장소",
                    DefaultRect: new WindowRect(_services.Framework.ScreenWidth - (PanelWidth + WinWidth + 40f), 120f, WinWidth, 0f),
                    Category:    WindowCategory.Tools,
                    Style:       WindowPanelStyle.GlassMenu)
                { Draggable = true, Closable = true, StartVisible = false,
                  ShouldRender = () => _services.ClientState.Phase == GamePhase.World
                                       && (_services.ClientState.UiState & GameUIState.Loading) == 0 },
                Root: BuildWin(() => Ui()?.Win),
                OnClose: () => _winControl?.SetVisible(false)));

            _shopControl = _services.Windows.Register(new WindowRegistration(
                Spec: new WindowSpec(
                    Id:          "autodungeon.shop",
                    Title:       "구매 목록",
                    DefaultRect: new WindowRect(_services.Framework.ScreenWidth - (PanelWidth + WinWidth + 40f), 160f, WinWidth, 0f),
                    Category:    WindowCategory.Tools,
                    Style:       WindowPanelStyle.GlassMenu)
                { Draggable = true, Closable = true, StartVisible = false,
                  ShouldRender = () => _services.ClientState.Phase == GamePhase.World
                                       && (_services.ClientState.UiState & GameUIState.Loading) == 0 },
                Root: BuildWin(() => Ui()?.Win2),
                OnClose: () => _shopControl?.SetVisible(false)));

            _notesControl = _services.Windows.Register(new WindowRegistration(
                Spec: new WindowSpec(
                    Id:          "autodungeon.notes",
                    Title:       "패치 노트",
                    DefaultRect: new WindowRect(_services.Framework.ScreenWidth - (PanelWidth + WinWidth + 40f), 200f, WinWidth, 0f),
                    Category:    WindowCategory.Tools,
                    Style:       WindowPanelStyle.GlassMenu)
                { Draggable = true, Closable = true, StartVisible = false,
                  ShouldRender = () => _services.ClientState.Phase == GamePhase.World
                                       && (_services.ClientState.UiState & GameUIState.Loading) == 0 },
                Root: BuildWin(() => Ui()?.Win3),
                OnClose: () => _notesControl?.SetVisible(false)));

            RegisterLauncher();
        }
        catch (Exception ex)
        {
            _services.Log.Warning("[BotBridge] panel unavailable: " + (ex.InnerException?.Message ?? ex.Message));
        }
    }

    /// <summary>(Re)creates the launcher tile with whatever icon we have right now.</summary>
    private void RegisterLauncher()
    {
        try { _launcherEntry?.Dispose(); } catch { }
        _launcherEntry = _services.Launcher.Register(new LauncherEntry(
            Title:   NameEn,                // stable identity (pin state); the shown text is TitleProvider
            IconPng: _iconPng,
            IconKey: null,
            OnOpen:  () => _window?.SetVisible(true))
        { Group = LauncherGroup.Plugin, TitleProvider = DisplayName });
    }

    private void DisposeUi()
    {
        StopAgent();
        try { _launcherEntry?.Dispose(); } catch { }
        try { _window?.Remove(); } catch { }
        try { _winControl?.Remove(); } catch { }
        try { _shopControl?.Remove(); } catch { }
        try { _notesControl?.Remove(); } catch { }
    }

    private void RequestStop()
    {
        _stopLatched = true;
        Volatile.Write(ref _cmd, null);
        _services.Log.Info("[BotBridge] stop requested from the in-game panel");
    }

    private string BotText()
    {
        long last = Volatile.Read(ref _lastRequestTicks);
        if (last == 0) return "연결된 적 없음";
        double sec = (Stopwatch.GetTimestamp() - last) / (double)Stopwatch.Frequency;
        return sec < 2.0 ? "연결됨" : $"끊김 ({sec:0}초 전 마지막 요청)";
    }

    private string ActionText()
    {
        if (_stopLatched) return "정지됨";
        MoveCommand? cmd = Volatile.Read(ref _cmd);
        if (cmd != null && Stopwatch.GetTimestamp() < cmd.ExpiresAt)
            return $"이동 중 -> ({cmd.X:0.0}, {cmd.Z:0.0})";
        return "대기";
    }

    private string PartyText()
    {
        try
        {
            IPartySnapshot p = _services.PartySnapshot;
            if (!p.IsAvailable) return "-";
            if (!p.IsInParty) return "솔로";
            return (p.IsLeader ? "파티장" : "파티원") + $" ({_services.PartyRoster.Members.Count}명)";
        }
        catch { return "-"; }
    }
}
