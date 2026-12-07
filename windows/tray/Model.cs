// What the SplitNet tray shows, worked out from state.json: no Windows Forms here, so
// tests/windows/tray-model runs these checks on any OS. Mirrors linux/splitnet-tray's icon_for and
// menu_model, so both trays say the same things.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;

namespace SplitNet
{
    public enum TrayIcon { On, Off, Warn, Wait }

    public sealed class MenuModel
    {
        public TrayIcon Icon;
        public string Summary = "";
        public bool Running;
        public List<string> Lines = new List<string>();
        public string General = "wifi", Proton = "auto", PhoneIface = "auto", WifiIface = "auto", Hotspot = "auto";
        public List<KeyValuePair<string, string>> Adapters = new List<KeyValuePair<string, string>>();
        public string Steam;
    }

    public static class Model
    {
        public static readonly string[][] GeneralChoices =
        {
            new[] { "wifi", "Wi-Fi" }, new[] { "proton", "Proton VPN, while it's connected" }, new[] { "phone", "Phone" },
        };
        public static readonly string[][] ProtonChoices =
        {
            new[] { "auto", "Proton VPN first, then the phone" }, new[] { "off", "Phone only (ignore Proton)" },
        };
        public static readonly string[][] HotspotChoices =
        {
            new[] { "auto", "Detect" }, new[] { "yes", "Yes: Steam may use the Wi-Fi" }, new[] { "no", "No" },
        };

        /// <summary>state.json, or an empty state. A running state that hasn't been rewritten for 20 s
        /// means the watcher died.</summary>
        public static Dictionary<string, object> ReadState(string path, DateTime utcNow)
        {
            Dictionary<string, object> st;
            try { st = Json.Parse(File.ReadAllText(path)) as Dictionary<string, object>; }
            catch (Exception) { st = null; }
            st = st ?? new Dictionary<string, object>();
            if (Bool(st, "running"))
            {
                double updated = Num(st, "updated");
                double now = (utcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
                if (now - updated > 20)
                {
                    st = new Dictionary<string, object>(st) { ["running"] = false, ["message"] = "The SplitNet watcher stopped answering" };
                }
            }
            return st;
        }

        public static KeyValuePair<TrayIcon, string> IconFor(Dictionary<string, object> st)
        {
            string message = Str(st, "message");
            if (!Bool(st, "running"))
            {
                if (!string.IsNullOrEmpty(message) && message != "stopped")
                    return Pair(TrayIcon.Warn, "SplitNet is off: " + message);
                return Pair(TrayIcon.Off, "SplitNet is off");
            }
            var links = Dict(st, "links");
            if (!string.IsNullOrEmpty(message)) return Pair(TrayIcon.Warn, message);
            if (Str(st, "phone_data") == "no-data")
                return Pair(TrayIcon.Warn, "The phone's mobile data isn't getting through; Steam waits");
            if (Dict(links, "phone") == null && !Bool(links, "wifi_is_phone"))
                return Pair(TrayIcon.Wait, "Steam waits for the phone");
            string steam = Str(Dict(st, "routes"), "steam");
            return Pair(TrayIcon.On, "Steam: " + (string.IsNullOrEmpty(steam) ? "phone" : steam));
        }

        /// <param name="rates">adapter name → (download, upload) bytes per second</param>
        public static MenuModel Build(Dictionary<string, object> st, IDictionary<string, double[]> rates)
        {
            var m = new MenuModel { Running = Bool(st, "running") };
            var routes = Dict(st, "routes");
            var links = Dict(st, "links");
            var settings = Dict(st, "settings");
            var icon = IconFor(st);
            m.Icon = icon.Key;
            m.Summary = icon.Value;
            m.Lines.Add((m.Running ? "SplitNet: on" : "SplitNet: off") +
                        (icon.Key == TrayIcon.On || icon.Key == TrayIcon.Off ? "" : " — " + icon.Value));
            if (m.Running && routes != null && routes.Count > 0)
            {
                m.Steam = Str(routes, "steam");
                m.Lines.Add("Steam & games: " + m.Steam);
                m.Lines.Add("Blocked sites: " + Str(routes, "blocked"));
                m.Lines.Add("Everyday traffic: " + Str(routes, "general"));
            }
            foreach (var role in new[] { new[] { "wifi", "Wi-Fi" }, new[] { "phone", "Phone" }, new[] { "proton", "Proton" } })
            {
                var a = Dict(links, role[0]);
                if (a != null)
                {
                    string name = Str(a, "name");
                    string speed = rates != null && rates.TryGetValue(name, out var r)
                        ? "  ↓" + FmtRate(r[0]) + " ↑" + FmtRate(r[1]) : "";
                    m.Lines.Add(role[1] + ": " + name + " (" + Str(a, "label") + ")" + speed);
                }
                else if (role[0] == "phone")
                {
                    m.Lines.Add("Phone: not connected" + (Bool(links, "wifi_is_phone") ? " (Wi-Fi is its hotspot)" : ""));
                }
            }
            m.General = Str(settings, "general", "wifi");
            m.Proton = Str(settings, "proton", "auto");
            m.PhoneIface = Str(settings, "phone_iface", "auto");
            m.WifiIface = Str(settings, "wifi_iface", "auto");
            m.Hotspot = Str(settings, "wifi_is_phone", "auto");
            if (st.TryGetValue("adapters", out var list) && list is List<object> adapters)
            {
                foreach (var o in adapters.OfType<Dictionary<string, object>>())
                {
                    string kind = Str(o, "kind"), ip = Str(o, "ipv4");
                    if (string.IsNullOrEmpty(ip) && kind != "wifi" && kind != "ethernet" && kind != "phone") continue;
                    string name = Str(o, "name");
                    m.Adapters.Add(new KeyValuePair<string, string>(name,
                        name + " — " + Str(o, "label") + (string.IsNullOrEmpty(ip) ? "" : ", " + ip)));
                }
            }
            return m;
        }

        public static string FmtRate(double bps)
        {
            if (bps >= 1e6) return (bps / 1e6).ToString("0.0", CultureInfo.InvariantCulture) + " MB/s";
            if (bps >= 1e3) return (bps / 1e3).ToString("0.0", CultureInfo.InvariantCulture) + " KB/s";
            return bps.ToString("0", CultureInfo.InvariantCulture) + " B/s";
        }

        /// <summary>NotifyIcon.Text throws past 63 characters on .NET Framework.</summary>
        public static string TipText(string text)
        {
            text = "SplitNet: " + (text ?? "");
            return text.Length <= 63 ? text : text.Substring(0, 62) + "…";
        }

        /// <summary>A command line argument quoted the way Windows' C runtime splits them.</summary>
        public static string Quote(string arg)
        {
            if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return arg;
            var sb = new StringBuilder("\"");
            int slashes = 0;
            foreach (char ch in arg)
            {
                if (ch == '\\') { slashes++; continue; }
                if (ch == '"') sb.Append('\\', slashes * 2 + 1);
                else sb.Append('\\', slashes);
                slashes = 0;
                sb.Append(ch);
            }
            sb.Append('\\', slashes * 2);
            return sb.Append('"').ToString();
        }

        // -- small accessors over parsed JSON ----------------------------------------------------

        static KeyValuePair<TrayIcon, string> Pair(TrayIcon i, string s) => new KeyValuePair<TrayIcon, string>(i, s);

        public static Dictionary<string, object> Dict(Dictionary<string, object> d, string key) =>
            d != null && d.TryGetValue(key, out var v) ? v as Dictionary<string, object> : null;

        public static string Str(Dictionary<string, object> d, string key, string fallback = "") =>
            d != null && d.TryGetValue(key, out var v) && v is string s ? s : fallback;

        public static bool Bool(Dictionary<string, object> d, string key) =>
            d != null && d.TryGetValue(key, out var v) && v is bool b && b;

        public static double Num(Dictionary<string, object> d, string key) =>
            d != null && d.TryGetValue(key, out var v) && v is double n ? n : 0;
    }

    /// <summary>A small JSON reader (objects → Dictionary, arrays → List, numbers → double), so the
    /// tray needs nothing beyond .NET Framework itself.</summary>
    public static class Json
    {
        public static object Parse(string text)
        {
            int i = 0;
            if (text.Length > 0 && text[0] == '﻿') i = 1;  // Windows PowerShell 5.1 may write a BOM
            object v = Value(text, ref i);
            Skip(text, ref i);
            if (i != text.Length) throw new FormatException("trailing text at " + i);
            return v;
        }

        static void Skip(string s, ref int i) { while (i < s.Length && char.IsWhiteSpace(s[i])) i++; }

        static object Value(string s, ref int i)
        {
            Skip(s, ref i);
            if (i >= s.Length) throw new FormatException("unexpected end");
            char c = s[i];
            if (c == '{')
            {
                var d = new Dictionary<string, object>();
                i++; Skip(s, ref i);
                if (s[i] == '}') { i++; return d; }
                while (true)
                {
                    Skip(s, ref i);
                    string k = String(s, ref i);
                    Skip(s, ref i);
                    if (s[i++] != ':') throw new FormatException("expected : at " + (i - 1));
                    d[k] = Value(s, ref i);
                    Skip(s, ref i);
                    char n = s[i++];
                    if (n == '}') return d;
                    if (n != ',') throw new FormatException("expected , or } at " + (i - 1));
                }
            }
            if (c == '[')
            {
                var l = new List<object>();
                i++; Skip(s, ref i);
                if (s[i] == ']') { i++; return l; }
                while (true)
                {
                    l.Add(Value(s, ref i));
                    Skip(s, ref i);
                    char n = s[i++];
                    if (n == ']') return l;
                    if (n != ',') throw new FormatException("expected , or ] at " + (i - 1));
                }
            }
            if (c == '"') return String(s, ref i);
            if (Word(s, ref i, "true")) return true;
            if (Word(s, ref i, "false")) return false;
            if (Word(s, ref i, "null")) return null;
            int start = i;
            while (i < s.Length && "+-0123456789.eE".IndexOf(s[i]) >= 0) i++;
            if (start == i) throw new FormatException("unexpected '" + c + "' at " + i);
            return double.Parse(s.Substring(start, i - start), NumberStyles.Float, CultureInfo.InvariantCulture);
        }

        static bool Word(string s, ref int i, string w)
        {
            if (string.CompareOrdinal(s, i, w, 0, w.Length) != 0) return false;
            i += w.Length;
            return true;
        }

        static string String(string s, ref int i)
        {
            if (s[i] != '"') throw new FormatException("expected a string at " + i);
            var sb = new StringBuilder();
            i++;
            while (true)
            {
                char c = s[i++];
                if (c == '"') return sb.ToString();
                if (c != '\\') { sb.Append(c); continue; }
                char e = s[i++];
                switch (e)
                {
                    case 'n': sb.Append('\n'); break;
                    case 't': sb.Append('\t'); break;
                    case 'r': sb.Append('\r'); break;
                    case 'b': sb.Append('\b'); break;
                    case 'f': sb.Append('\f'); break;
                    case 'u': sb.Append((char)Convert.ToInt32(s.Substring(i, 4), 16)); i += 4; break;
                    default: sb.Append(e); break;
                }
            }
        }
    }
}
