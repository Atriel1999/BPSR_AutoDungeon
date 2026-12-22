using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Threading;
using Stellar.Abstractions.Domain;
using Stellar.Abstractions.Services;

namespace Stellar.BotBridge;

// The panel's content does not live here. The bot (a Python program outside the game) decides
// what the panel shows and what its controls mean; this file only knows how to draw a small set
// of building blocks and report clicks back.
//
//   POST /ui/model   body = the whole panel as JSON (see ParseModel)
//   GET  /ui/events  -> the clicks since the last call, oldest first
//
// Why this split: everything in a plugin needs a game restart to change, and the bot's options,
// dungeon list and recorder are exactly the parts that keep changing. With the layout described
// by the bot, adding a setting or a button is an edit to a Python file.
//
// Building blocks ("kind" of a row):
//   text      a line of text
//   dropdown  one of "options", current = "index"          -> event value = picked index
//   toggle    a switch, current = "on"                      -> event value = "1" / "0"
//   stepper   [-] text [+] suffix                           -> event value = "-1" / "+1"
//             with "editable": the text is a field          -> event value = "=" + what was typed
//   input     a one-line text field showing "text"          -> event value = what was typed (on Enter)
//   button    one wide button                               -> event value = ""
//   buttons   up to three buttons side by side ("buttons")  -> event id = that button's id
// A tab with "log": true shows the log lines instead of rows.
//
// Controls answer immediately: a pick/flip is applied to the local copy of the model right away
// and the bot's next model confirms (or corrects) it. Without that every click would visibly lag
// by one round trip.
public sealed partial class Plugin
{
    private const int MaxTabs = 5, MaxRows = 16, MaxLines = 4, MaxLog = 40, MaxRowButtons = 3;
    private const float PanelWidth = 400f, LabelWidth = 92f, ControlWidth = 268f;
    // Second window ("windows" in the model): a scrolling list, e.g. waypoints to download.
    private const int MaxWinRows = 80;
    private const float WinWidth = 560f, WinListHeight = 460f, EntryButtonsWidth = 150f;

    private UiModel? _ui;                                   // written by the HTTP thread
    private long _agentSeenTicks;                           // last /ui/* request
    private readonly ConcurrentQueue<UiEvent> _uiEvents = new();
    private int _tab;                                       // main thread only

    private readonly struct UiEvent
    {
        public readonly string Id, Value;
        public UiEvent(string id, string value) { Id = id; Value = value; }
    }

    private sealed class UiButton
    {
        public string Id = "", Text = "";
        public bool Enabled = true, Filled, Stop;
    }

    private sealed class UiRow
    {
        public string Id = "", Label = "", Kind = "text", Suffix = "";
        public volatile string Text = "";
        public bool Editable;               // stepper: the value can also be typed
        public string[] Options = Array.Empty<string>();
        public volatile int Index = -1;
        public volatile bool On;
        public bool Enabled = true, Filled, Stop;
        public UiButton[] Buttons = Array.Empty<UiButton>();
    }

    private sealed class UiTab
    {
        public string Name = "";
        public bool Log;
        public UiRow[] Rows = Array.Empty<UiRow>();
    }

    private sealed class UiWin
    {
        public string Title = "";
        public string[] Lines = Array.Empty<string>();
        public UiRow[] Rows = Array.Empty<UiRow>();
        public int Open;                    // bumped by the bot to show the window
    }

    private sealed class UiModel
    {
        public string Title = "", Status = "", Tone = "";
        public string[] Lines = Array.Empty<string>();
        public UiTab[] Tabs = Array.Empty<UiTab>();
        public UiWin? Win;                  // waypoint storage window
        public UiWin? Win2;                 // seal shop order window
        public UiWin? Win3;                 // patch notes window
        public string[] Log = Array.Empty<string>();
    }

    // ── HTTP thread ──────────────────────────────────────────────────────────

    private (int, string) UiSetModel(string body)
    {
        Volatile.Write(ref _agentSeenTicks, Stopwatch.GetTimestamp());
        try
        {
            Volatile.Write(ref _ui, ParseModel(body));
            return (200, "{\"ok\":true}");
        }
        catch (Exception ex)
        {
            var sb = new StringBuilder("{\"ok\":false");
            Json.Str(sb, "error", "bad model: " + ex.Message);
            return (400, sb.Append('}').ToString());
        }
    }

    private (int, string) UiDrainEvents()
    {
        Volatile.Write(ref _agentSeenTicks, Stopwatch.GetTimestamp());
        var sb = new StringBuilder("{\"ok\":true,\"events\":[");
        bool first = true;
        while (_uiEvents.TryDequeue(out UiEvent e))
        {
            if (!first) sb.Append(',');
            first = false;
            sb.Append("{\"t\":0");
            Json.Str(sb, "id", e.Id);
            Json.Str(sb, "value", e.Value);
            sb.Append('}');
        }
        sb.Append(']');
        Json.Bool(sb, "has_model", Volatile.Read(ref _ui) != null);
        Json.Bool(sb, "stop_requested", _stopLatched);
        return (200, sb.Append('}').ToString());
    }

    private static string Str(JsonElement o, string key, string fallback = "")
        => o.TryGetProperty(key, out JsonElement v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? fallback : fallback;

    private static bool Flag(JsonElement o, string key, bool fallback = false)
        => o.TryGetProperty(key, out JsonElement v)
            ? v.ValueKind == JsonValueKind.True || (v.ValueKind != JsonValueKind.False && fallback)
            : fallback;

    private static string[] Strings(JsonElement o, string key, int max)
    {
        if (!o.TryGetProperty(key, out JsonElement arr) || arr.ValueKind != JsonValueKind.Array) return Array.Empty<string>();
        var list = new List<string>();
        foreach (JsonElement e in arr.EnumerateArray())
        {
            if (list.Count >= max) break;
            list.Add(e.ValueKind == JsonValueKind.String ? e.GetString() ?? "" : e.ToString());
        }
        return list.ToArray();
    }

    private static UiModel ParseModel(string json)
    {
        using JsonDocument doc = JsonDocument.Parse(json);
        JsonElement root = doc.RootElement;
        var m = new UiModel
        {
            Title = Str(root, "title"), Status = Str(root, "status"), Tone = Str(root, "tone"),
            Lines = Strings(root, "lines", MaxLines),
            Log = Strings(root, "log", MaxLog),
        };
        var tabs = new List<UiTab>();
        if (root.TryGetProperty("tabs", out JsonElement tabArr) && tabArr.ValueKind == JsonValueKind.Array)
            foreach (JsonElement t in tabArr.EnumerateArray())
            {
                if (tabs.Count >= MaxTabs) break;
                var tab = new UiTab { Name = Str(t, "name"), Log = Flag(t, "log") };
                tab.Rows = ParseRows(t, MaxRows);
                tabs.Add(tab);
            }
        m.Tabs = tabs.ToArray();
        m.Win = ParseWin(root, "window");
        m.Win2 = ParseWin(root, "window2");
        m.Win3 = ParseWin(root, "window3");
        return m;
    }

    private static UiWin? ParseWin(JsonElement root, string key)
    {
        if (!root.TryGetProperty(key, out JsonElement w) || w.ValueKind != JsonValueKind.Object) return null;
        var win = new UiWin { Title = Str(w, "title"), Lines = Strings(w, "lines", MaxLines), Rows = ParseRows(w, MaxWinRows) };
        if (w.TryGetProperty("open", out JsonElement op) && op.ValueKind == JsonValueKind.Number && op.TryGetInt32(out int n))
            win.Open = n;
        return win;
    }

    private static UiRow[] ParseRows(JsonElement o, int max)
    {
        var rows = new List<UiRow>();
        if (o.TryGetProperty("rows", out JsonElement rowArr) && rowArr.ValueKind == JsonValueKind.Array)
            foreach (JsonElement r in rowArr.EnumerateArray())
            {
                if (rows.Count >= max) break;
                var row = new UiRow
                {
                    Id = Str(r, "id"), Label = Str(r, "label"), Kind = Str(r, "kind", "text"),
                    Text = Str(r, "text"), Options = Strings(r, "options", 64),
                    Suffix = Str(r, "suffix"), Editable = Flag(r, "editable"),
                    Enabled = Flag(r, "enabled", true), Filled = Flag(r, "filled"), Stop = Flag(r, "stop"),
                    On = Flag(r, "on"),
                };
                if (r.TryGetProperty("index", out JsonElement ix) && ix.ValueKind == JsonValueKind.Number
                    && ix.TryGetInt32(out int index)) row.Index = index;
                var buttons = new List<UiButton>();
                if (r.TryGetProperty("buttons", out JsonElement bArr) && bArr.ValueKind == JsonValueKind.Array)
                    foreach (JsonElement b in bArr.EnumerateArray())
                    {
                        if (buttons.Count >= MaxRowButtons) break;
                        buttons.Add(new UiButton
                        {
                            Id = Str(b, "id"), Text = Str(b, "text"),
                            Enabled = Flag(b, "enabled", true), Filled = Flag(b, "filled"), Stop = Flag(b, "stop"),
                        });
                    }
                row.Buttons = buttons.ToArray();
                rows.Add(row);
            }
        return rows.ToArray();
    }

    // ── main thread: reading the model ───────────────────────────────────────

    private bool AgentConnected()
    {
        long seen = Volatile.Read(ref _agentSeenTicks);
        return seen != 0 && Stopwatch.GetTimestamp() - seen < 4 * Stopwatch.Frequency;
    }

    /// <summary>The model, but only while the bot is still talking to us.</summary>
    private UiModel? Ui() => AgentConnected() ? Volatile.Read(ref _ui) : null;

    private UiTab? TabNow()
    {
        UiModel? m = Ui();
        if (m == null || m.Tabs.Length == 0) return null;
        if (_tab >= m.Tabs.Length) _tab = 0;
        return m.Tabs[_tab];
    }

    private UiRow? RowAt(int i)
    {
        UiTab? t = TabNow();
        return t != null && !t.Log && i < t.Rows.Length ? t.Rows[i] : null;
    }

    private UiButton? ButtonAt(int row, int i)
    {
        UiRow? r = RowAt(row);
        return r != null && i < r.Buttons.Length ? r.Buttons[i] : null;
    }

    private void Emit(string id, string value, bool stop = false)
    {
        if (stop) RequestStop();                 // works even if the bot has stopped listening
        // "win_open" shows the second window right away (the bot still gets the event, to fill it)
        if (id == "win_open") { try { _winControl?.SetVisible(true); } catch { } }
        // "open:..." buttons show the purchase-list window right away (the bot fills it)
        if (id.StartsWith("open:", StringComparison.Ordinal)) { try { _shopControl?.SetVisible(true); } catch { } }
        if (id.Length == 0 || _uiEvents.Count >= 200) return;
        _uiEvents.Enqueue(new UiEvent(id, value));
    }

    // ── element tree ─────────────────────────────────────────────────────────

    private Func<ColorRgba?> Muted => () => (ColorRgba?)_services.Theme.Colors.TextMuted;

    private HudElement BuildPanel()
    {
        var tabButtons = new HudElement[MaxTabs];
        for (int i = 0; i < MaxTabs; i++)
        {
            int k = i;
            tabButtons[i] = new ConditionalElement(
                () => { UiModel? m = Ui(); return m != null && k < m.Tabs.Length; },
                new ButtonElement(
                    Label:   () => { UiModel? m = Ui(); return m != null && k < m.Tabs.Length ? m.Tabs[k].Name : ""; },
                    OnClick: () => _tab = k,
                    Active:  () => _tab == k));
        }

        var lines = new HudElement[MaxLines];
        for (int i = 0; i < MaxLines; i++)
        {
            int k = i;
            lines[i] = new TextElement(() => { UiModel? m = Ui(); return m != null && k < m.Lines.Length ? m.Lines[k] : ""; },
                                       Color: Muted, Width: PanelWidth - 30f);
        }

        var rows = new HudElement[MaxRows];
        for (int i = 0; i < MaxRows; i++) rows[i] = BuildRow(i);

        var log = new HudElement[MaxLog];
        for (int i = 0; i < MaxLog; i++)
        {
            int k = i;
            log[i] = new TextElement(() => { UiModel? m = Ui(); return m != null && k < m.Log.Length ? m.Log[k] : ""; },
                                     Width: PanelWidth - 44f, FontSize: 12);
        }

        HudElement connected = new ColumnElement(new HudElement[]
        {
            new RowElement(new HudElement[]
            {
                new TextElement(() => Ui()?.Title ?? "", Emphasis: true),
                new SpacerElement(0f, 0f),
                new ConditionalElement(() => (Ui()?.Status.Length ?? 0) > 0,
                    new PillElement(() => Ui()?.Status ?? "", StatusColor)),
            }, Gap: 6f),
            new ListElement(() => Ui()?.Lines.Length ?? 0, lines, 1, 0f, 0f),
            new RowElement(tabButtons, Gap: 6f),
            new SeparatorElement(),
            new ConditionalElement(
                () => TabNow()?.Log ?? false,
                new ScrollElement(new ListElement(() => Ui()?.Log.Length ?? 0, log, 1, 0f, 0f), 300f),
                new ListElement(() => { UiTab? t = TabNow(); return t == null || t.Log ? 0 : t.Rows.Length; }, rows, 1, 0f, 0f)),
        }, Gap: 8f);

        HudElement disconnected = new ColumnElement(new HudElement[]
        {
            new TextElement(() => "봇 프로그램이 연결되어 있지 않습니다.", Emphasis: true),
            new TextElement(AgentNoteText, Color: Muted, Width: PanelWidth - 30f),
            new ButtonElement(
                Label:   () => "봇 프로그램 켜기",
                OnClick: StartAgentManually,
                Enabled: () => !_agentStarting,
                Width:   PanelWidth - 30f),
        }, Gap: 6f);

        return new ColumnElement(new HudElement[]
        {
            new ConditionalElement(() => Ui() != null, connected, disconnected),
            new SeparatorElement(),
            new TextElement(FooterText, Color: Muted, Width: PanelWidth - 30f, FontSize: 12),
            new ConditionalElement(
                () => Ui()?.Win3 != null,
                new ButtonElement(
                    Label:   () => "패치 노트",
                    OnClick: () => { try { _notesControl?.SetVisible(true); } catch { } },
                    Width:   PanelWidth - 30f)),
            new ConditionalElement(
                () => _stopLatched,
                new ButtonElement(
                    Label:   () => "정지됨 - 누르면 해제",
                    OnClick: () => _stopLatched = false,
                    Width:   PanelWidth - 30f)),
        }, Gap: 8f);
    }

    private ColorRgba? StatusColor()
    {
        try
        {
            return (Ui()?.Tone ?? "") switch
            {
                "ok"   => _services.Theme.Colors.HpFill,
                "warn" => _services.Theme.Colors.Gold,
                "err"  => _services.Theme.Colors.Warning,
                _      => (ColorRgba?)null,
            };
        }
        catch { return null; }
    }

    private HudElement BuildRow(int i) => BuildRowFor(() => RowAt(i), PanelWidth);

    /// <summary>One row of a panel. <paramref name="row"/> gives the row to show (null = nothing),
    /// <paramref name="width"/> is the width of the window it sits in.</summary>
    private HudElement BuildRowFor(Func<UiRow?> row, float width)
    {
        UiButton? Btn(int k) { UiRow? r = row(); return r != null && k < r.Buttons.Length ? r.Buttons[k] : null; }
        HudElement Kind(string kind, HudElement body)
            => new ConditionalElement(() => row()?.Kind == kind, body);

        var pair = new HudElement[MaxRowButtons];
        for (int b = 0; b < MaxRowButtons; b++)
        {
            int k = b;
            pair[b] = new ConditionalElement(
                () => Btn(k) != null,
                new ButtonElement(
                    Label:   () => Btn(k)?.Text ?? "",
                    OnClick: () => { UiButton? x = Btn(k); if (x != null) Emit(x.Id, "", x.Stop); },
                    Enabled: () => Btn(k)?.Enabled ?? false,
                    Active:  () => Btn(k)?.Filled ?? false));
        }

        return new RowElement(new HudElement[]
        {
            new ConditionalElement(
                () => (row()?.Label.Length ?? 0) > 0,
                new CellElement(new TextElement(() => row()?.Label ?? "", Color: Muted), Width: LabelWidth)),

            Kind("text", new TextElement(() => row()?.Text ?? "",
                                         Width: width - 30f - LabelWidth)),

            Kind("dropdown", new DropdownElement(
                Selected: () => row()?.Index ?? -1,
                Options:  () => row()?.Options ?? Array.Empty<string>(),
                OnSelect: picked =>
                {
                    UiRow? r = row();
                    if (r == null || !r.Enabled) return;
                    r.Index = picked;
                    Emit(r.Id, picked.ToString());
                },
                Width: ControlWidth)),

            // The switch's own label is read once when the panel is built (before any model
            // exists), so it would stay empty. The caption is a separate text next to it.
            Kind("toggle", new RowElement(new HudElement[]
            {
                new ToggleElement(
                    Label:   () => "",
                    Get:     () => row()?.On ?? false,
                    Set:     value =>
                    {
                        UiRow? r = row();
                        if (r == null) return;
                        r.On = value;
                        Emit(r.Id, value ? "1" : "0");
                    },
                    Enabled: () => row()?.Enabled ?? false),
                new TextElement(() => row()?.Text ?? ""),
                // optional button after the caption ("buttons"[0]), e.g. the purchase list
                new ConditionalElement(
                    () => (row()?.Buttons.Length ?? 0) > 0,
                    new ButtonElement(
                        Label:   () => { UiRow? r = row(); return r != null && r.Buttons.Length > 0 ? r.Buttons[0].Text : ""; },
                        OnClick: () => { UiRow? r = row(); if (r != null && r.Buttons.Length > 0) Emit(r.Buttons[0].Id, "", r.Buttons[0].Stop); },
                        Enabled: () => { UiRow? r = row(); return r != null && r.Buttons.Length > 0 && r.Buttons[0].Enabled; },
                        Active:  () => { UiRow? r = row(); return r != null && r.Buttons.Length > 0 && r.Buttons[0].Filled; })),
            }, Gap: 8f)),

            Kind("input", new InputElement(
                Get:    () => row()?.Text ?? "",
                Submit: text => { UiRow? r = row(); if (r != null && r.Enabled) Emit(r.Id, text ?? ""); },
                Width:  ControlWidth)),

            Kind("stepper", new RowElement(new HudElement[]
            {
                new ButtonElement(Label: () => "-", OnClick: () => { UiRow? r = row(); if (r != null) Emit(r.Id, "-1"); },
                                  Enabled: () => row()?.Enabled ?? false, Width: 40f),
                // The value between the buttons. When the row is "editable" it is a text field:
                // type a number and press Enter (or click elsewhere). The field re-reads its
                // text only when what we return changes, so the typed text is put into the row
                // first - then the bot's corrected value ("abc" -> back to "5") is a change too.
                new ConditionalElement(
                    () => { UiRow? r = row(); return r != null && r.Editable && r.Enabled; },
                    new InputElement(
                        Get:    () => row()?.Text ?? "",
                        Submit: typed =>
                        {
                            UiRow? r = row();
                            if (r == null || !r.Enabled) return;
                            string text = (typed ?? "").Trim();
                            if (text == r.Text) return;         // leaving the field untouched is not an edit
                            r.Text = text;
                            Emit(r.Id, "=" + text);
                        },
                        Width: 110f) { SingleLine = true },
                    new CellElement(new TextElement(() => row()?.Text ?? "", Align: TextAlign.Center), Width: 110f)),
                new ButtonElement(Label: () => "+", OnClick: () => { UiRow? r = row(); if (r != null) Emit(r.Id, "+1"); },
                                  Enabled: () => row()?.Enabled ?? false, Width: 40f),
                new TextElement(() => row()?.Suffix ?? "", Color: Muted),
            }, Gap: 6f)),

            Kind("button", new ButtonElement(
                Label:   () => row()?.Text ?? "",
                OnClick: () => { UiRow? r = row(); if (r != null) Emit(r.Id, "", r.Stop); },
                Enabled: () => row()?.Enabled ?? false,
                Active:  () => row()?.Filled ?? false,
                Width:   width - 30f)),

            Kind("buttons", new RowElement(pair, Gap: 6f)),

            // A list line: text on the left, the row's buttons on the right.
            Kind("entry", new RowElement(new HudElement[]
            {
                new CellElement(new TextElement(() => row()?.Text ?? "", Width: width - 40f - EntryButtonsWidth),
                                Width: width - 40f - EntryButtonsWidth),
                new RowElement(pair, Gap: 6f),
            }, Gap: 6f)),
        }, Gap: 6f);
    }

    /// <summary>A side window (waypoint storage, seal shop order): a few lines on top and a scrolling list of rows.</summary>
    private HudElement BuildWin(Func<UiWin?> WinNow)
    {
        UiRow? WinRowAt(int i)
        {
            UiWin? w = WinNow();
            return w != null && i < w.Rows.Length ? w.Rows[i] : null;
        }
        var lines = new HudElement[MaxLines];
        for (int i = 0; i < MaxLines; i++)
        {
            int k = i;
            lines[i] = new TextElement(() => { UiWin? w = WinNow(); return w != null && k < w.Lines.Length ? w.Lines[k] : ""; },
                                       Color: Muted, Width: WinWidth - 30f);
        }
        var rows = new HudElement[MaxWinRows];
        for (int i = 0; i < MaxWinRows; i++)
        {
            int k = i;
            rows[i] = BuildRowFor(() => WinRowAt(k), WinWidth);
        }
        HudElement connected = new ColumnElement(new HudElement[]
        {
            new TextElement(() => WinNow()?.Title ?? "", Emphasis: true),
            new ListElement(() => WinNow()?.Lines.Length ?? 0, lines, 1, 0f, 0f),
            new SeparatorElement(),
            new ScrollElement(new ListElement(() => WinNow()?.Rows.Length ?? 0, rows, 1, 0f, 0f), WinListHeight),
        }, Gap: 8f);
        return new ConditionalElement(() => WinNow() != null, connected,
            new TextElement(() => "오토던전 프로그램이 연결되어 있지 않습니다.", Color: Muted, Width: WinWidth - 30f));
    }

    private string FooterText()
    {
        string port = _server != null ? $"포트 {_server.Port}" : "포트 열지 못함";
        return $"{port} · {BotText()} · {ActionText()} · {PartyText()}";
    }
}
