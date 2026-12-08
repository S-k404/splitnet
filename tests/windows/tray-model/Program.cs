using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using SplitNet;

static class Program
{
    static int fails, count;

    static void Check(string name, bool ok, string detail = "")
    {
        count++;
        Console.WriteLine((ok ? "  ok    " : "  FAIL  ") + name + (ok ? "" : "  " + detail));
        if (!ok) fails++;
    }

    static string Show(IEnumerable<string> xs) => "[" + string.Join(" | ", xs) + "]";

    static int Main(string[] args)
    {
        var cases = (List<object>)Json.Parse(File.ReadAllText(args[0]));
        foreach (Dictionary<string, object> c in cases)
        {
            string name = (string)c["name"];
            var st = (Dictionary<string, object>)c["state"];
            var rates = ((Dictionary<string, object>)c["rates"]).ToDictionary(
                kv => kv.Key, kv => ((List<object>)kv.Value).Select(v => (double)v).ToArray());
            var want = (Dictionary<string, object>)c["expect"];
            var m = Model.Build(st, rates);
            string icon = "splitnet-" + m.Icon.ToString().ToLowerInvariant();
            Check(name + ": icon", icon == (string)want["icon"], icon + " vs " + want["icon"]);
            Check(name + ": summary", m.Summary == (string)want["summary"], m.Summary + " vs " + want["summary"]);
            var lines = ((List<object>)want["lines"]).Cast<string>().ToList();
            Check(name + ": lines", m.Lines.SequenceEqual(lines), Show(m.Lines) + " vs " + Show(lines));
            Check(name + ": picks", m.General == (string)want["general"] && m.Proton == (string)want["proton"] &&
                  m.PhoneIface == (string)want["phone_iface"] && m.WifiIface == (string)want["wifi_iface"] && m.Hotspot == (string)want["hotspot"]);
            var adapters = ((List<object>)want["adapters"]).Cast<List<object>>().Select(a => a[0] + "=" + a[1]).ToList();
            var got = m.Adapters.Select(a => a.Key + "=" + a.Value).ToList();
            Check(name + ": adapters", got.SequenceEqual(adapters), Show(got) + " vs " + Show(adapters));
        }

        string tmp = Path.GetTempFileName();
        File.WriteAllText(tmp, "\uFEFF{\"running\": true, \"updated\": 1000, \"message\": \"\"}");
        var stale = Model.ReadState(tmp, new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(1030));
        Check("a state not rewritten for 20 s is off", !Model.Bool(stale, "running") && Model.Str(stale, "message").Contains("stopped answering"));
        var fresh = Model.ReadState(tmp, new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(1005));
        Check("a fresh state (with a byte-order mark) is read", Model.Bool(fresh, "running"));
        File.WriteAllText(tmp, "{not json");
        Check("a broken state file is an empty state", Model.ReadState(tmp, DateTime.UtcNow).Count == 0);
        File.Delete(tmp);
        Check("a missing state file is an empty state", Model.ReadState(tmp, DateTime.UtcNow).Count == 0);

        Check("tooltip fits in 63 characters", Model.TipText(new string('x', 200)).Length == 63);
        Check("short tooltip kept", Model.TipText("Steam: phone") == "SplitNet: Steam: phone");
        Check("quoting", Model.Quote("Wi-Fi") == "Wi-Fi" && Model.Quote("Ethernet 2") == "\"Ethernet 2\"" &&
              Model.Quote(@"C:\Program Files\SplitNet\") == "\"C:\\Program Files\\SplitNet\\\\\"" &&
              Model.Quote("a\"b") == "\"a\\\"b\"" && Model.Quote("") == "\"\"");
        var j = (Dictionary<string, object>)Json.Parse("{\"a\": [1, -2.5e1, true, null, \"x\\u00e9\\n\"], \"b\": {}}");
        var arr = (List<object>)j["a"];
        Check("JSON reader", (double)arr[0] == 1 && (double)arr[1] == -25 && (bool)arr[2] && arr[3] == null && (string)arr[4] == "xé\n");

        Console.WriteLine();
        Console.WriteLine(fails == 0 ? $"ALL PASSED ({count} checks)" : $"{fails} of {count} FAILED");
        return fails;
    }
}
