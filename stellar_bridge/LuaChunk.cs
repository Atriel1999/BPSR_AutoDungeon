using System.Globalization;
using System.Text;

namespace Stellar.BotBridge;

/// <summary>
/// Wraps caller-supplied Lua so it can be run through the framework's fire-and-forget
/// <c>ILua.DoString</c> and still report back what happened.
///
/// <c>DoString</c> returns nothing and an error escaping it would travel back through the
/// IL2CPP interop trampoline, so the caller's code is never pasted into the chunk as code.
/// It is embedded as a string literal and compiled with <c>loadstring</c> at run time. That
/// way a syntax error in the caller's code is an ordinary Lua value we can report, not a
/// compile failure of the chunk itself.
///
/// Results come back through three globals:
///   __bb_id   the job id, so the reader knows the chunk it is looking at actually ran
///   __bb_ok   true if the code compiled and ran without raising
///   __bb_res  tostring() of what the code returned, or the error message
/// </summary>
internal static class LuaChunk
{
    internal const string IdGlobal = "__bb_id";
    internal const string OkGlobal = "__bb_ok";
    internal const string ResultGlobal = "__bb_res";

    internal static string Wrap(string code, long id)
    {
        var sb = new StringBuilder(code.Length + 512);
        sb.Append("pcall(function()\n");
        sb.Append("rawset(_G,'").Append(OkGlobal).Append("',false)\n");
        sb.Append("rawset(_G,'").Append(ResultGlobal).Append("',nil)\n");
        sb.Append("rawset(_G,'").Append(IdGlobal).Append("',")
          .Append(id.ToString(CultureInfo.InvariantCulture)).Append(")\n");
        sb.Append("local f, err = (loadstring or load)(").Append(Quote(code)).Append(", '=bridge')\n");
        sb.Append("if not f then rawset(_G,'").Append(ResultGlobal)
          .Append("','compile error: '..tostring(err)) return end\n");
        sb.Append("local ok, res = pcall(f)\n");
        sb.Append("rawset(_G,'").Append(OkGlobal).Append("', ok and true or false)\n");
        sb.Append("if res ~= nil then rawset(_G,'").Append(ResultGlobal).Append("', tostring(res)) end\n");
        sb.Append("end)");
        return sb.ToString();
    }

    /// <summary>
    /// A Lua long-bracket string literal holding <paramref name="code"/> verbatim. The bracket
    /// level is raised until the closing delimiter cannot occur inside the code, so nothing in
    /// the code can terminate the literal early.
    /// </summary>
    internal static string Quote(string code)
    {
        int level = 1;
        while (code.Contains("]" + new string('=', level) + "]")) level++;
        string eq = new string('=', level);
        // Lua drops a newline that immediately follows the opening bracket, so add one to
        // sacrifice; otherwise code starting with a newline would lose it. The newline before
        // the closer keeps a trailing ']' in the code from merging with the delimiter.
        return "[" + eq + "[\n" + code + "\n]" + eq + "]";
    }
}
