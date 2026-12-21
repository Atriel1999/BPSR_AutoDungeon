using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Text;
using System.Threading;
using Il2CppInterop.Runtime.InteropTypes.Arrays;
using Stellar.Abstractions.Domain;
using Stellar.Abstractions.Services;
using UnityEngine;

namespace Stellar.BotBridge;

/// <summary>
/// GET /enemies[?r=radius][&amp;dicts=MonsterDict,BossDict] - the monsters the game client currently
/// knows about, with HP and position. This is what lets the bot run without a packet sniffer.
///
/// The list comes straight from the game's own entity manager (<c>Panda.ZGame.ZEntityMgr</c>), which
/// keeps one dictionary per entity kind. The game assemblies are not compile-time references, so
/// everything is resolved by reflection once and cached; if a name is missing after a game update
/// the reply says which one instead of throwing.
///
/// Policy stays out of here on purpose. Every entity is reported with its flags (boss, summon,
/// belongs to a player, ...) and the bot decides what counts as an enemy. Changing the bot is a
/// restart of a Python script; changing this file is a restart of the game.
/// </summary>
public sealed partial class Plugin
{
    private const int AttrHp = 11310, AttrMaxHp = 11320;      // Zproto.EAttrType
    private const int MaxEntities = 400;

    private static readonly string[] DefaultDicts = { "MonsterDict", "BossDict" };
    private static readonly HashSet<string> AllowedDicts = new(StringComparer.Ordinal)
    {
        "MonsterDict", "BossDict", "NpcDict", "PetDict", "ToyDict", "CollectionDict", "ZoneDict",
        "CanHitSceneObjDict", "CanHitCharDict", "EntityDict",
    };

    private readonly System.Collections.Concurrent.ConcurrentQueue<EnemyJob> _enemyJobs = new();

    private sealed class EnemyJob
    {
        public string[] Dicts = DefaultDicts;
        public float Radius = -1f;                 // < 0: no distance filter
        public readonly ManualResetEventSlim Done = new(false);
        public string? Json;
    }

    // ── HTTP thread ──────────────────────────────────────────────────────────

    private (int, string) Enemies(IReadOnlyDictionary<string, string> q)
    {
        var job = new EnemyJob();
        if (TryFloat(q, "r", out float r) && r > 0f) job.Radius = r;
        if (q.TryGetValue("dicts", out string? raw) && raw.Length > 0)
        {
            var picked = new List<string>();
            foreach (string name in raw.Split(','))
                if (AllowedDicts.Contains(name) && !picked.Contains(name)) picked.Add(name);
            if (picked.Count == 0)
                return (400, "{\"ok\":false,\"error\":\"dicts: none of those is a known entity dictionary\"}");
            job.Dicts = picked.ToArray();
        }

        _enemyJobs.Enqueue(job);
        if (!job.Done.Wait(1500))
            return (200, "{\"ok\":false,\"error\":\"the game did not answer within 1.5s (loading screen?)\"}");
        return (200, job.Json ?? "{\"ok\":false,\"error\":\"no result\"}");
    }

    // ── main thread ──────────────────────────────────────────────────────────

    private void RunEnemyJobs()
    {
        for (int budget = 2; budget > 0 && _enemyJobs.TryDequeue(out EnemyJob? job); budget--)
        {
            try { job.Json = BuildEnemies(job); }
            catch (Exception ex)
            {
                var sb = new StringBuilder("{\"ok\":false");
                Json.Str(sb, "error", Short(ex));
                job.Json = sb.Append('}').ToString();
            }
            job.Done.Set();
        }
    }

    private string BuildEnemies(EnemyJob job)
    {
        var sb = new StringBuilder(2048);
        sb.Append("{\"ok\":true");
        Json.Str(sb, "version", Version);

        bool inWorld = false;
        try { inWorld = _services.ClientState.Phase == GamePhase.World; } catch { }
        Json.Bool(sb, "in_world", inWorld);
        try { Json.Str(sb, "scene", _services.ClientState.CurrentSceneName); } catch { }

        bool hasPos = TryGetLocal(out float px, out float py, out float pz, out _);
        Json.Bool(sb, "has_pos", hasPos);
        Json.Num(sb, "x", px); Json.Num(sb, "y", py); Json.Num(sb, "z", pz);

        var errors = new List<string>();
        var rows = new List<string>();
        var counts = new StringBuilder("{");
        string via = "none";
        int total = 0;

        EntityApi? api = EnsureEntityApi(errors);
        object? mgr = null;
        if (api != null)
        {
            try { mgr = StellarInterop.GetSingleton(api.EntMgr); }
            catch (Exception ex) { errors.Add("ZEntityMgr.Instance: " + Short(ex)); }
            if (mgr == null) errors.Add("ZEntityMgr.Instance is null (not logged in yet?)");
        }

        if (api != null && mgr != null)
        {
            var seen = new HashSet<long>();
            foreach (string dictName in job.Dicts)
            {
                var found = new List<KeyValuePair<long, object?>>();
                string how = Enumerate(api, mgr, dictName, found, errors);
                if (how != "none" && how != "empty") via = how;
                else if (via == "none") via = how;
                if (counts.Length > 1) counts.Append(',');
                counts.Append('"').Append(dictName).Append("\":").Append(found.Count);

                foreach (KeyValuePair<long, object?> kv in found)
                {
                    if (!seen.Add(kv.Key)) continue;
                    total++;
                    if (rows.Count >= MaxEntities) continue;
                    try
                    {
                        string? row = Describe(api, mgr, kv.Key, kv.Value, dictName,
                                               hasPos, px, pz, job.Radius);
                        if (row != null) rows.Add(row);
                    }
                    catch (Exception ex)
                    {
                        if (errors.Count < 8) errors.Add("entity " + kv.Key + ": " + Short(ex));
                    }
                }
            }
        }
        counts.Append('}');

        Json.Str(sb, "via", via);
        sb.Append(",\"total\":").Append(total);
        sb.Append(",\"dicts\":").Append(counts);
        sb.Append(",\"errors\":[");
        for (int i = 0; i < errors.Count && i < 8; i++)
        {
            if (i > 0) sb.Append(',');
            int start = sb.Length;
            Json.Str(sb, "e", errors[i]);          // writes ,"e":"..." - keep only the string
            sb.Remove(start, 5);
        }
        sb.Append("],\"enemies\":[");
        for (int i = 0; i < rows.Count; i++)
        {
            if (i > 0) sb.Append(',');
            sb.Append(rows[i]);
        }
        sb.Append("]}");
        return sb.ToString();
    }

    /// <summary>One entity as a JSON object, or null when it is outside the requested radius.</summary>
    private string? Describe(EntityApi api, object mgr, long uuid, object? ent, string dictName,
                             bool hasPlayer, float px, float pz, float radius)
    {
        ent ??= api.GetEntity.Invoke(mgr, new object[] { uuid });
        var id = new EntityId(uuid);

        // Position: the framework's own lookup first, the model transform as a fallback.
        bool hasPos = false;
        float x = 0f, y = 0f, z = 0f;
        try
        {
            if (_services.EntityTransforms.TryGetTransform(id, out Position3D p, out _))
            { x = p.X; y = p.Y; z = p.Z; hasPos = true; }
        }
        catch { }
        if (!hasPos && ent != null && api.Model != null && api.ModelGoComp != null && api.Position != null)
        {
            try
            {
                object? model = api.Model.GetValue(ent);
                object? go = model == null ? null : api.ModelGoComp.GetValue(model);
                if (go != null && api.Position.GetValue(go) is Vector3 v)
                { x = v.x; y = v.y; z = v.z; hasPos = true; }
            }
            catch { }
        }

        if (radius > 0f && hasPlayer && hasPos)
        {
            float dx = x - px, dz = z - pz;
            if (dx * dx + dz * dz > radius * radius) return null;
        }

        // HP: the entity's own attribute store first (what the game's HP bars read), the combat
        // wire mirror as a fallback.
        long hp = -1, maxHp = -1;
        string hpSrc = "none";
        if (ent != null && api.GetAttrLong != null)
        {
            try
            {
                maxHp = Convert.ToInt64(api.GetAttrLong.Invoke(ent, new object[] { api.BoxMaxHp!, true }) ?? -1L);
                hp    = Convert.ToInt64(api.GetAttrLong.Invoke(ent, new object[] { api.BoxHp!, true }) ?? -1L);
                hpSrc = "attr";
            }
            catch { hp = maxHp = -1; }
        }
        if (maxHp <= 0)
        {
            try
            {
                EntityVitals v = _services.CombatLookup.GetVitals(id);
                if (v.IsKnown) { hp = v.Hp; maxHp = v.MaxHp; hpSrc = v.HasHpObservation ? "wire" : "wire_max_only"; }
            }
            catch { }
        }

        var sb = new StringBuilder(256);
        sb.Append("{\"id\":\"").Append(uuid.ToString(CultureInfo.InvariantCulture)).Append('"');
        sb.Append(",\"hp\":").Append(hp).Append(",\"max_hp\":").Append(maxHp);
        Json.Str(sb, "hp_src", hpSrc);
        Json.Bool(sb, "has_pos", hasPos);
        Json.Num(sb, "x", x); Json.Num(sb, "y", y); Json.Num(sb, "z", z);
        Json.Str(sb, "dict", dictName);
        Json.Bool(sb, "resolved", ent != null);
        if (ent != null)
        {
            Flag(sb, "boss", api.IsBoss, ent);
            Flag(sb, "elite", api.IsElite, ent);
            Flag(sb, "summon", api.IsSummon, ent);
            Flag(sb, "belong_player", api.IsBelongPlayer, ent);
            Flag(sb, "in_view", api.IsInView, ent);
            Number(sb, "base_id", api.BaseId, ent);
            Number(sb, "ent_id", api.EntId, ent);
            Number(sb, "top_summoner", api.TopSummonUuid, ent, asString: true);
            try { if (api.EntType != null) Json.Str(sb, "type", api.EntType.GetValue(ent)?.ToString()); } catch { }
        }
        try { Json.Str(sb, "name", _services.CombatLookup.GetEntityName(id)); } catch { }
        sb.Append('}');
        return sb.ToString();
    }

    private static void Flag(StringBuilder sb, string key, PropertyInfo? prop, object ent)
    {
        if (prop == null) return;
        try { if (prop.GetValue(ent) is bool b) Json.Bool(sb, key, b); } catch { }
    }

    private static void Number(StringBuilder sb, string key, PropertyInfo? prop, object ent, bool asString = false)
    {
        if (prop == null) return;
        try
        {
            long v = Convert.ToInt64(prop.GetValue(ent) ?? 0L);
            sb.Append(",\"").Append(key).Append("\":");
            if (asString) sb.Append('"').Append(v.ToString(CultureInfo.InvariantCulture)).Append('"');
            else sb.Append(v.ToString(CultureInfo.InvariantCulture));
        }
        catch { }
    }

    private static string Short(Exception ex)
    {
        Exception e = ex is TargetInvocationException && ex.InnerException != null ? ex.InnerException : ex;
        return e.GetType().Name + ": " + e.Message;
    }

    // ── enumeration ──────────────────────────────────────────────────────────

    /// <summary>
    /// Fills <paramref name="found"/> with (uuid, entity-or-null) from one of the manager's
    /// dictionaries and says how it got them. Three ways, safest first:
    ///   keys        copy the dictionary's keys into a plain long[] and look each one up
    ///   enumerator  walk the dictionary with its own enumerator
    ///   scan        walk the manager's flat list of every entity id and keep the ones that are
    ///               in the dictionary (ContainsKey)
    /// Returns "empty" for an empty dictionary and "none" when nothing worked.
    /// </summary>
    private static string Enumerate(EntityApi api, object mgr, string dictName,
                                    List<KeyValuePair<long, object?>> found, List<string> errors)
    {
        const BindingFlags pubInst = BindingFlags.Public | BindingFlags.Instance;
        object? dict;
        try { dict = api.EntMgr.GetProperty(dictName, pubInst)?.GetValue(mgr); }
        catch (Exception ex) { errors.Add(dictName + ": " + Short(ex)); return "none"; }
        if (dict == null) { errors.Add(dictName + ": not found on ZEntityMgr"); return "none"; }

        Type dt = dict.GetType();
        int count;
        try { count = Convert.ToInt32(dt.GetProperty("Count", pubInst)!.GetValue(dict)); }
        catch (Exception ex) { errors.Add(dictName + ".Count: " + Short(ex)); return "none"; }
        if (count <= 0) return "empty";
        if (count > 20000) { errors.Add(dictName + ".Count is implausible: " + count); return "none"; }

        // 1) keys -> long[]
        try
        {
            object? keys = dt.GetProperty("Keys", pubInst)?.GetValue(dict);
            MethodInfo? copy = null;
            if (keys != null)
                foreach (MethodInfo m in keys.GetType().GetMethods(pubInst))
                {
                    if (m.Name != "CopyTo") continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 2 && ps[1].ParameterType == typeof(int)
                        && ps[0].ParameterType.IsAssignableFrom(typeof(Il2CppStructArray<long>)))
                    { copy = m; break; }
                }
            if (copy != null)
            {
                var arr = new Il2CppStructArray<long>(count);
                copy.Invoke(keys, new object[] { arr, 0 });
                for (int i = 0; i < count; i++) found.Add(new KeyValuePair<long, object?>(arr[i], null));
                return "keys";
            }
            errors.Add(dictName + ": Keys.CopyTo(long[], int) not found");
        }
        catch (Exception ex) { found.Clear(); errors.Add(dictName + " keys: " + Short(ex)); }

        // 2) the dictionary's own enumerator
        try
        {
            object? en = dt.GetMethod("GetEnumerator", pubInst, null, Type.EmptyTypes, null)?.Invoke(dict, null);
            if (en != null)
            {
                Type et = en.GetType();
                MethodInfo moveNext = et.GetMethod("MoveNext", pubInst, null, Type.EmptyTypes, null)!;
                PropertyInfo current = et.GetProperty("Current", pubInst)!;
                PropertyInfo? pKey = null, pValue = null;
                for (int guard = count + 8; guard > 0 && (bool)moveNext.Invoke(en, null)!; guard--)
                {
                    object? kv = current.GetValue(en);
                    if (kv == null) continue;
                    pKey ??= kv.GetType().GetProperty("Key", pubInst);
                    pValue ??= kv.GetType().GetProperty("Value", pubInst);
                    found.Add(new KeyValuePair<long, object?>(
                        Convert.ToInt64(pKey!.GetValue(kv)), pValue!.GetValue(kv)));
                }
                return "enumerator";
            }
            errors.Add(dictName + ": GetEnumerator() not found");
        }
        catch (Exception ex) { found.Clear(); errors.Add(dictName + " enumerator: " + Short(ex)); }

        // 3) every entity id the manager iterates, filtered by membership
        try
        {
            object? ids = api.EntMgr.GetProperty("entityIterKeys_", pubInst)?.GetValue(mgr);
            MethodInfo? contains = dt.GetMethod("ContainsKey", pubInst, null, new[] { typeof(long) }, null);
            if (ids != null && contains != null)
            {
                Type lt = ids.GetType();
                int n = Convert.ToInt32(lt.GetProperty("Count", pubInst)!.GetValue(ids));
                PropertyInfo item = lt.GetProperty("Item", pubInst)!;
                for (int i = 0; i < n && i < 20000; i++)
                {
                    long uuid = Convert.ToInt64(item.GetValue(ids, new object[] { i }));
                    if ((bool)contains.Invoke(dict, new object[] { uuid })!)
                        found.Add(new KeyValuePair<long, object?>(uuid, null));
                }
                return "scan";
            }
            errors.Add(dictName + ": entityIterKeys_ / ContainsKey not found");
        }
        catch (Exception ex) { found.Clear(); errors.Add(dictName + " scan: " + Short(ex)); }

        return "none";
    }

    // ── reflection (resolved once) ───────────────────────────────────────────

    private sealed class EntityApi
    {
        public Type EntMgr = null!;
        public MethodInfo GetEntity = null!;       // ZEntityMgr.GetEntity(long)
        public MethodInfo? GetAttrLong;            // ZEntity.GetAttr<long>(EAttrType, bool)
        public object? BoxHp, BoxMaxHp;
        public PropertyInfo? Model, ModelGoComp, Position;
        public PropertyInfo? IsBoss, IsElite, IsSummon, IsBelongPlayer, IsInView;
        public PropertyInfo? BaseId, EntId, TopSummonUuid, EntType;
    }

    private EntityApi? _entityApi;
    private long _entityApiRetryAt;
    private string? _entityApiError;

    private EntityApi? EnsureEntityApi(List<string> errors)
    {
        if (_entityApi != null) return _entityApi;
        long now = Stopwatch.GetTimestamp();
        if (now < _entityApiRetryAt)
        {
            if (_entityApiError != null) errors.Add(_entityApiError);
            return null;
        }
        _entityApiRetryAt = now + 5 * Stopwatch.Frequency;     // game types load lazily: retry, but not every frame

        try
        {
            const BindingFlags pubInst = BindingFlags.Public | BindingFlags.Instance;
            Type? entMgr  = StellarInterop.FindType("Panda.ZGame.ZEntityMgr");
            Type? entType = StellarInterop.FindType("Panda.ZGame.ZEntity");
            if (entMgr == null || entType == null)
            {
                _entityApiError = "game types not loaded yet (ZEntityMgr=" + (entMgr != null) + ", ZEntity=" + (entType != null) + ")";
                errors.Add(_entityApiError);
                return null;
            }

            var api = new EntityApi { EntMgr = entMgr };
            MethodInfo? getEntity = null;
            foreach (MethodInfo m in entMgr.GetMethods(pubInst))
                if (m.Name == "GetEntity" && m.GetParameters() is { Length: 1 } ps && ps[0].ParameterType == typeof(long))
                { getEntity = m; break; }
            if (getEntity == null)
            {
                _entityApiError = "ZEntityMgr.GetEntity(long) not found";
                errors.Add(_entityApiError);
                return null;
            }
            api.GetEntity = getEntity;

            Type? attrEnum = StellarInterop.FindType("Zproto.EAttrType");
            if (attrEnum != null)
            {
                foreach (MethodInfo m in entType.GetMethods(pubInst))
                {
                    if (m.Name != "GetAttr" || !m.IsGenericMethodDefinition) continue;
                    ParameterInfo[] ps = m.GetParameters();
                    if (ps.Length == 2 && ps[0].ParameterType == attrEnum && ps[1].ParameterType == typeof(bool))
                    { api.GetAttrLong = m.MakeGenericMethod(typeof(long)); break; }
                }
                api.BoxHp = Enum.ToObject(attrEnum, AttrHp);
                api.BoxMaxHp = Enum.ToObject(attrEnum, AttrMaxHp);
            }

            api.Model = entType.GetProperty("Model", pubInst);
            api.ModelGoComp = api.Model?.PropertyType.GetProperty("ModelGoComp", pubInst);
            api.Position = api.ModelGoComp?.PropertyType.GetProperty("Position", pubInst);

            api.IsBoss = entType.GetProperty("IsBoss", pubInst);
            api.IsElite = entType.GetProperty("IsElite", pubInst);
            api.IsSummon = entType.GetProperty("IsSummon", pubInst);
            api.IsBelongPlayer = entType.GetProperty("IsBelongPlayer", pubInst);
            api.IsInView = entType.GetProperty("IsInView", pubInst);
            api.BaseId = entType.GetProperty("BaseId", pubInst);
            api.EntId = entType.GetProperty("EntId", pubInst);
            api.TopSummonUuid = entType.GetProperty("TopSummonUuid", pubInst);
            api.EntType = entType.GetProperty("EntType", pubInst);

            _entityApi = api;
            _entityApiError = null;
            _services.Log.Info("[BotBridge] entity api resolved: getAttr=" + (api.GetAttrLong != null)
                               + " modelPos=" + (api.Position != null));
            return api;
        }
        catch (Exception ex)
        {
            _entityApiError = "entity api resolve failed: " + Short(ex);
            errors.Add(_entityApiError);
            return null;
        }
    }
}
