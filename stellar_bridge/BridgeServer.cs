using System;
using System.Collections.Generic;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace Stellar.BotBridge;

/// <summary>
/// A deliberately tiny HTTP/1.1 server bound to 127.0.0.1 only.
///
/// Why not <c>HttpListener</c>: on Windows it goes through http.sys, which wants a URL ACL for
/// anything but a few special-cased prefixes. A raw <see cref="TcpListener"/> on the loopback
/// address has no such dependency and is all a local actuator needs.
///
/// Runs on its own background thread and NEVER touches game or framework state. The handler it
/// is given must only read/write data that is safe off the main thread (the plugin hands it
/// immutable snapshots, a volatile command slot and a job queue).
/// </summary>
internal sealed class BridgeServer : IDisposable
{
    /// <param name="body">Request body for POST (UTF-8), empty for GET.</param>
    internal delegate (int Status, string Body) Handler(
        string path, IReadOnlyDictionary<string, string> query, string body);

    /// <summary>
    /// Required on every request. A browser page cannot add a custom header to a cross-origin
    /// request without a CORS preflight (which this server never answers), so a web page you
    /// happen to have open cannot make your character walk or run code in your game.
    /// </summary>
    internal const string RequiredHeader = "x-bot-bridge";

    private const int MaxHead = 16 * 1024;
    private const int MaxBody = 256 * 1024;

    private readonly Handler _handler;
    private TcpListener? _listener;
    private Thread? _thread;
    private volatile bool _running;

    internal int Port { get; }

    /// <summary>Why the server is not listening, if it is not (e.g. port already in use).</summary>
    internal string? StartError { get; private set; }
    internal int Errors;

    internal BridgeServer(int port, Handler handler)
    {
        Port = port;
        _handler = handler;
    }

    internal bool Start()
    {
        try
        {
            // ExclusiveAddressUse: without it a second game client could "successfully" bind the
            // same port and the two would steal each other's requests.
            _listener = new TcpListener(IPAddress.Loopback, Port) { ExclusiveAddressUse = true };
            _listener.Start();
        }
        catch (Exception ex)
        {
            StartError = ex.Message;
            _listener = null;
            return false;
        }
        _running = true;
        _thread = new Thread(AcceptLoop) { IsBackground = true, Name = "BotBridge.Http" };
        _thread.Start();
        return true;
    }

    public void Dispose()
    {
        _running = false;
        try { _listener?.Stop(); } catch { }   // unblocks AcceptTcpClient
        _listener = null;
    }

    private void AcceptLoop()
    {
        while (_running)
        {
            TcpClient client;
            try { client = _listener!.AcceptTcpClient(); }
            catch { if (_running) Interlocked.Increment(ref Errors); continue; }

            // Requests are tiny and there is one client (the bot), so serve inline. The timeouts
            // mean a client that connects and then stalls cannot wedge the loop.
            try
            {
                using (client)
                {
                    client.NoDelay = true;
                    client.ReceiveTimeout = 500;
                    client.SendTimeout = 500;
                    Serve(client.GetStream());
                }
            }
            catch { Interlocked.Increment(ref Errors); }
        }
    }

    private void Serve(NetworkStream stream)
    {
        if (!ReadRequest(stream, out string head, out byte[] bodyStart))
        {
            Write(stream, 400, "{\"ok\":false,\"error\":\"bad request\"}");
            return;
        }

        string[] lines = head.Split(new[] { "\r\n" }, StringSplitOptions.None);
        string[] req = lines[0].Split(' ');
        if (req.Length < 2 || (req[0] != "GET" && req[0] != "POST"))
        {
            Write(stream, 405, "{\"ok\":false,\"error\":\"GET or POST only\"}");
            return;
        }

        bool authorised = false;
        int contentLength = 0;
        for (int i = 1; i < lines.Length; i++)
        {
            int colon = lines[i].IndexOf(':');
            if (colon <= 0) continue;
            string name = lines[i].Substring(0, colon).Trim().ToLowerInvariant();
            if (name == RequiredHeader) authorised = true;
            else if (name == "content-length") int.TryParse(lines[i].Substring(colon + 1).Trim(), out contentLength);
        }
        // The body is consumed BEFORE any rejection is sent. Closing a socket that still has
        // unread request data makes Windows reset the connection, and the client then sees
        // "connection reset" instead of the 403/413 explaining what it did wrong.
        string body = "";
        if (req[0] == "POST")
        {
            if (contentLength < 0 || contentLength > MaxBody)
            {
                Drain(stream, contentLength - bodyStart.Length);
                Write(stream, 413, "{\"ok\":false,\"error\":\"body too large\"}");
                return;
            }
            var buf = new byte[contentLength];
            int have = Math.Min(bodyStart.Length, contentLength);
            Buffer.BlockCopy(bodyStart, 0, buf, 0, have);
            while (have < contentLength)
            {
                int got = stream.Read(buf, have, contentLength - have);
                if (got <= 0) { Write(stream, 400, "{\"ok\":false,\"error\":\"short body\"}"); return; }
                have += got;
            }
            body = Encoding.UTF8.GetString(buf);
        }

        if (!authorised)
        {
            Write(stream, 403, "{\"ok\":false,\"error\":\"missing X-Bot-Bridge header\"}");
            return;
        }

        string target = req[1];
        string path = target;
        var query = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        int q = target.IndexOf('?');
        if (q >= 0)
        {
            path = target.Substring(0, q);
            foreach (string pair in target.Substring(q + 1).Split('&'))
            {
                if (pair.Length == 0) continue;
                int eq = pair.IndexOf('=');
                string k = eq < 0 ? pair : pair.Substring(0, eq);
                string v = eq < 0 ? "" : pair.Substring(eq + 1);
                // '+' means space in a query string; UnescapeDataString alone leaves it as '+'.
                query[Uri.UnescapeDataString(k)] = Uri.UnescapeDataString(v.Replace('+', ' '));
            }
        }

        (int status, string responseBody) = _handler(path, query, body);
        Write(stream, status, responseBody);
    }

    /// <summary>
    /// Reads up to the blank line that ends the request head. Whatever arrived after it in the
    /// same read is the start of the body and is handed back in <paramref name="bodyStart"/>.
    /// </summary>
    private static bool ReadRequest(NetworkStream stream, out string head, out byte[] bodyStart)
    {
        head = "";
        bodyStart = Array.Empty<byte>();
        var buf = new byte[MaxHead];
        int n = 0;
        int scanned = 0;
        while (n < buf.Length)
        {
            int got = stream.Read(buf, n, buf.Length - n);
            if (got <= 0) return false;
            n += got;
            for (int i = Math.Max(3, scanned); i < n; i++)
            {
                if (buf[i - 3] == '\r' && buf[i - 2] == '\n' && buf[i - 1] == '\r' && buf[i] == '\n')
                {
                    head = Encoding.ASCII.GetString(buf, 0, i - 3);
                    int rest = n - (i + 1);
                    if (rest > 0)
                    {
                        bodyStart = new byte[rest];
                        Buffer.BlockCopy(buf, i + 1, bodyStart, 0, rest);
                    }
                    return true;
                }
            }
            scanned = n;
        }
        return false;
    }

    /// <summary>Reads and discards up to <paramref name="remaining"/> bytes (capped), best effort.</summary>
    private static void Drain(NetworkStream stream, long remaining)
    {
        const long Cap = 4L * 1024 * 1024;      // do not let a bogus Content-Length keep us reading forever
        if (remaining > Cap) remaining = Cap;
        var scratch = new byte[16 * 1024];
        try
        {
            while (remaining > 0)
            {
                int got = stream.Read(scratch, 0, (int)Math.Min(scratch.Length, remaining));
                if (got <= 0) break;
                remaining -= got;
            }
        }
        catch { }   // timeout or reset: nothing more to read either way
    }

    private static void Write(NetworkStream stream, int status, string body)
    {
        string reason = status switch
        {
            200 => "OK", 400 => "Bad Request", 403 => "Forbidden", 404 => "Not Found",
            405 => "Method Not Allowed", 413 => "Payload Too Large", _ => "Error",
        };
        byte[] payload = Encoding.UTF8.GetBytes(body);
        string head = "HTTP/1.1 " + status + " " + reason + "\r\n" +
                      "Content-Type: application/json; charset=utf-8\r\n" +
                      "Content-Length: " + payload.Length + "\r\n" +
                      "Connection: close\r\n\r\n";
        byte[] headBytes = Encoding.ASCII.GetBytes(head);
        stream.Write(headBytes, 0, headBytes.Length);
        stream.Write(payload, 0, payload.Length);
        stream.Flush();
    }
}
