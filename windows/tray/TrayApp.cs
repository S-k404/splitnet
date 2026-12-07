// SplitNet's Windows tray icon: the state at a glance (green on, blue waiting for the phone, amber
// problem, grey off), live routes and link speeds, and quick picks that run windows\splitnet.ps1.
// It runs as administrator (app.manifest), like the commands it runs; `splitnet.ps1 install`
// registers a sign-in task so that needs no prompt.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Net.NetworkInformation;
using System.Reflection;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace SplitNet
{
    static class Program
    {
        [STAThread]
        static int Main()
        {
            using (var mutex = new Mutex(true, @"Local\SplitNetTray", out bool first))
            {
                if (!first) return 0;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new TrayApp());
            }
            return 0;
        }
    }

    sealed class TrayApp : ApplicationContext
    {
        static readonly string StateDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "SplitNet");
        static readonly string StatePath = Path.Combine(StateDir, "state.json");
        static readonly string EventsPath = Path.Combine(StateDir, "events.log");
        static readonly string SettingsPath = Path.Combine(StateDir, "settings.json");
        const string TaskName = "SplitNet Tray";

        readonly string script = FindScript();
        readonly Control ui = new Control();
        readonly NotifyIcon icon;
        readonly ContextMenuStrip menu = new ContextMenuStrip();
        readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 2000 };
        readonly Dictionary<TrayIcon, Icon> icons = new Dictionary<TrayIcon, Icon>();
        readonly List<ToolStripLabel> info = new List<ToolStripLabel>();
        readonly Dictionary<string, long[]> lastBytes = new Dictionary<string, long[]>();
        DateTime lastTime = DateTime.UtcNow;
        ToolStripMenuItem toggle, restart, general, proton, phone, wifi, hotspot, autostart;
        string adapterKey;
        TrayIcon? lastIcon;
        string lastSteam;
        bool running;
        int pending;

        public TrayApp()
        {
            ui.CreateControl();  // for BeginInvoke from the background commands
            int size = Math.Max(SystemInformation.SmallIconSize.Width, 16);
            foreach (TrayIcon t in Enum.GetValues(typeof(TrayIcon))) icons[t] = DrawIcon(t, size);
            BuildMenu();
            icon = new NotifyIcon { Icon = icons[TrayIcon.Off], Text = "SplitNet", ContextMenuStrip = menu, Visible = true };
            icon.MouseUp += (s, e) =>
            {
                // A left click opens the same menu (NotifyIcon only does that for the right button).
                if (e.Button == MouseButtons.Left)
                    typeof(NotifyIcon).GetMethod("ShowContextMenu", BindingFlags.Instance | BindingFlags.NonPublic)?.Invoke(icon, null);
            };
            menu.Opening += (s, e) => Refresh();
            timer.Tick += (s, e) => Refresh();
            timer.Start();
            Refresh();
            if (script == null)
                icon.ShowBalloonTip(8000, "SplitNet", "splitnet.ps1 wasn't found next to SplitNetTray.exe.", ToolTipIcon.Error);
            Task.Run(() =>
            {
                bool task = Run("schtasks.exe", "/Query /TN " + Model.Quote(TaskName), 10000).Item1 == 0;
                ui.BeginInvoke((Action)(() => autostart.Checked = task));
            });
        }

        // -- menu ----------------------------------------------------------------------------------

        void BuildMenu()
        {
            for (int i = 0; i < 7; i++)
            {
                var l = new ToolStripLabel("SplitNet") { Visible = i == 0 };
                if (i == 0) l.Font = new Font(l.Font, FontStyle.Bold);
                info.Add(l);
                menu.Items.Add(l);
            }
            menu.Items.Add(new ToolStripSeparator());
            toggle = Item("Start SplitNet", () => RunScript(true, running ? "stop" : "start"));
            restart = Item("Restart", () => RunScript(true, "restart"));
            menu.Items.Add(new ToolStripSeparator());
            general = Radio("Everyday traffic", Model.GeneralChoices, "general");
            proton = Radio("Blocked sites && engines", Model.ProtonChoices, "proton");
            phone = Radio("Phone adapter", new[] { new[] { "auto", "Automatic" } }, "phone");
            wifi = Radio("Wi-Fi adapter", new[] { new[] { "auto", "Automatic" } }, "wifi");
            hotspot = Radio("Wi-Fi is the phone's hotspot", Model.HotspotChoices, "hotspot");
            menu.Items.Add(new ToolStripSeparator());
            Item("Status…", ShowStatus);
            Item("Open Log", () => OpenInNotepad(EventsPath));
            Item("Edit Settings File", () =>
            {
                if (!File.Exists(SettingsPath)) { Directory.CreateDirectory(StateDir); File.WriteAllText(SettingsPath, "{}\r\n"); }
                OpenInNotepad(SettingsPath);
            });
            autostart = Item("Show This Icon at Sign-in", ToggleAutostart);
            menu.Items.Add(new ToolStripSeparator());
            Item("Quit (SplitNet keeps running)", () => { icon.Visible = false; Application.Exit(); });
        }

        ToolStripMenuItem Item(string text, Action onClick)
        {
            var it = new ToolStripMenuItem(text);
            it.Click += (s, e) => onClick();
            menu.Items.Add(it);
            return it;
        }

        ToolStripMenuItem Radio(string title, string[][] choices, string key)
        {
            var parent = new ToolStripMenuItem(title);
            SetChoices(parent, choices, key);
            menu.Items.Add(parent);
            return parent;
        }

        void SetChoices(ToolStripMenuItem parent, IEnumerable<string[]> choices, string key)
        {
            parent.DropDownItems.Clear();
            foreach (var c in choices)
            {
                string value = c[0];
                var it = new ToolStripMenuItem(c[1].Replace("&", "&&")) { Tag = value };
                it.Click += (s, e) =>
                {
                    if (!it.Checked) { Check(parent, value); RunScript(false, "set", key, value); }
                };
                parent.DropDownItems.Add(it);
            }
        }

        static void Check(ToolStripMenuItem parent, string value)
        {
            foreach (ToolStripMenuItem it in parent.DropDownItems.OfType<ToolStripMenuItem>())
                it.Checked = (string)it.Tag == value;
        }

        // -- updates -------------------------------------------------------------------------------

        void Refresh()
        {
            var st = Model.ReadState(StatePath, DateTime.UtcNow);
            var m = Model.Build(st, Rates(st));
            running = m.Running;
            for (int i = 0; i < info.Count; i++)
            {
                info[i].Text = i < m.Lines.Count ? m.Lines[i].Replace("&", "&&") : "";
                info[i].Visible = i < m.Lines.Count;
            }
            toggle.Text = m.Running ? "Stop SplitNet" : "Start SplitNet";
            restart.Enabled = m.Running && pending == 0;
            toggle.Enabled = pending == 0;
            string key = string.Join("\n", m.Adapters.Select(a => a.Value));
            if (key != adapterKey)
            {
                adapterKey = key;
                var choices = new[] { new[] { "auto", "Automatic" } }.Concat(m.Adapters.Select(a => new[] { a.Key, a.Value })).ToList();
                SetChoices(phone, choices, "phone");
                SetChoices(wifi, choices, "wifi");
            }
            if (pending == 0)
            {
                Check(general, m.General);
                Check(proton, m.Proton);
                Check(phone, m.PhoneIface);
                Check(wifi, m.WifiIface);
                Check(hotspot, m.Hotspot);
            }
            if (m.Icon != lastIcon) { lastIcon = m.Icon; icon.Icon = icons[m.Icon]; }
            icon.Text = Model.TipText(m.Summary);
            string steam = m.Running ? m.Steam : null;
            if (lastSteam != null && !string.IsNullOrEmpty(steam) && steam != lastSteam)
                icon.ShowBalloonTip(4000, "SplitNet", "Steam & games: " + steam, ToolTipIcon.Info);
            lastSteam = steam;
        }

        Dictionary<string, double[]> Rates(Dictionary<string, object> st)
        {
            var now = DateTime.UtcNow;
            double dt = Math.Max((now - lastTime).TotalSeconds, 0.5);
            lastTime = now;
            var rates = new Dictionary<string, double[]>();
            var links = Model.Dict(st, "links");
            var names = new[] { "wifi", "phone", "proton" }.Select(r => Model.Str(Model.Dict(links, r), "name"))
                .Where(n => n.Length > 0).ToList();
            if (names.Count == 0) return rates;
            try
            {
                foreach (var ni in NetworkInterface.GetAllNetworkInterfaces().Where(n => names.Contains(n.Name)))
                {
                    var s = ni.GetIPStatistics();
                    if (lastBytes.TryGetValue(ni.Name, out var prev))
                        rates[ni.Name] = new[] { Math.Max(s.BytesReceived - prev[0], 0) / dt, Math.Max(s.BytesSent - prev[1], 0) / dt };
                    lastBytes[ni.Name] = new[] { s.BytesReceived, s.BytesSent };
                }
            }
            catch (NetworkInformationException) { }
            return rates;
        }

        // -- actions -------------------------------------------------------------------------------

        void RunScript(bool tell, params string[] args)
        {
            if (script == null) return;
            pending++;
            Refresh();
            Task.Run(() =>
            {
                string ps = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
                string line = "-NoProfile -ExecutionPolicy Bypass -File " + Model.Quote(script) + " " +
                              string.Join(" ", args.Select(Model.Quote));
                var res = Run(ps, line, 120000);
                ui.BeginInvoke((Action)(() =>
                {
                    pending--;
                    Refresh();
                    if (res.Item1 != 0)
                    {
                        string why = res.Item2.Split('\n').Select(l => l.Trim()).LastOrDefault(l => l.Length > 0) ?? "failed";
                        icon.ShowBalloonTip(8000, "SplitNet: " + args[0] + " failed", why, ToolTipIcon.Error);
                    }
                    else if (tell)
                    {
                        icon.ShowBalloonTip(3000, "SplitNet", args[0] == "stop" ? "Stopped: Windows routes apply" : "Running", ToolTipIcon.Info);
                    }
                }));
            });
        }

        /// <summary>(exit code, output and errors) of a hidden process.</summary>
        static Tuple<int, string> Run(string exe, string arguments, int timeoutMs)
        {
            try
            {
                var psi = new ProcessStartInfo(exe, arguments)
                {
                    UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
                };
                using (var p = Process.Start(psi))
                {
                    var err = p.StandardError.ReadToEndAsync();
                    string output = p.StandardOutput.ReadToEnd();
                    if (!p.WaitForExit(timeoutMs)) { try { p.Kill(); } catch (InvalidOperationException) { } return Tuple.Create(-1, "timed out"); }
                    return Tuple.Create(p.ExitCode, output + err.Result);
                }
            }
            catch (Exception e) { return Tuple.Create(-1, e.Message); }
        }

        void ShowStatus()
        {
            var form = new Form
            {
                Text = "SplitNet status", Width = 760, Height = 460, StartPosition = FormStartPosition.CenterScreen,
                Icon = icons[lastIcon ?? TrayIcon.Off], ShowInTaskbar = true,
            };
            var box = new TextBox
            {
                Multiline = true, ReadOnly = true, Dock = DockStyle.Fill, ScrollBars = ScrollBars.Both, WordWrap = false,
                Font = new Font(FontFamily.GenericMonospace, 9.5f), Text = "Checking…",
            };
            form.Controls.Add(box);
            form.Show();
            form.Activate();
            Task.Run(() =>
            {
                string ps = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
                string head = "-NoProfile -ExecutionPolicy Bypass -File " + Model.Quote(script ?? "splitnet.ps1");
                string text = Run(ps, head + " status", 30000).Item2 + "\r\nAdapters:\r\n" + Run(ps, head + " links", 30000).Item2;
                if (!form.IsDisposed) form.BeginInvoke((Action)(() => { box.Text = text.Replace("\r\n", "\n").Replace("\n", "\r\n"); box.Select(0, 0); }));
            });
        }

        static void OpenInNotepad(string path)
        {
            try { Process.Start("notepad.exe", Model.Quote(path)); } catch (Exception) { }
        }

        void ToggleAutostart()
        {
            bool on = !autostart.Checked;
            Task.Run(() =>
            {
                Tuple<int, string> res;
                if (on)
                {
                    string xml = Path.Combine(Path.GetTempPath(), "splitnet-tray-task.xml");
                    File.WriteAllText(xml, TaskXml(Application.ExecutablePath), Encoding.Unicode);
                    res = Run("schtasks.exe", "/Create /F /TN " + Model.Quote(TaskName) + " /XML " + Model.Quote(xml), 15000);
                    try { File.Delete(xml); } catch (IOException) { }
                }
                else
                {
                    res = Run("schtasks.exe", "/Delete /F /TN " + Model.Quote(TaskName), 15000);
                }
                ui.BeginInvoke((Action)(() =>
                {
                    if (res.Item1 == 0) autostart.Checked = on;
                    else icon.ShowBalloonTip(8000, "SplitNet", res.Item2.Trim(), ToolTipIcon.Error);
                }));
            });
        }

        /// <summary>A sign-in task that opens the tray as administrator with no prompt, on battery too
        /// and with no time limit (Task Scheduler's defaults would stop it).</summary>
        static string TaskXml(string exe)
        {
            string user = System.Security.SecurityElement.Escape(WindowsIdentity.GetCurrent().Name);
            return "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n" +
                   "<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">\r\n" +
                   "  <RegistrationInfo><Description>The SplitNet tray icon.</Description></RegistrationInfo>\r\n" +
                   $"  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger></Triggers>\r\n" +
                   $"  <Principals><Principal id=\"Author\"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType>" +
                   "<RunLevel>HighestAvailable</RunLevel></Principal></Principals>\r\n" +
                   "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" +
                   "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>" +
                   "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>7</Priority></Settings>\r\n" +
                   $"  <Actions Context=\"Author\"><Exec><Command>{System.Security.SecurityElement.Escape(exe)}</Command></Exec></Actions>\r\n" +
                   "</Task>\r\n";
        }

        static string FindScript()
        {
            // Installed: next to the exe. Built from the repository: windows\tray\bin\Release\net48\.
            var dir = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
            for (int i = 0; i < 6 && dir != null; i++, dir = dir.Parent)
            {
                string p = Path.Combine(dir.FullName, "splitnet.ps1");
                if (File.Exists(p)) return p;
            }
            return null;
        }

        // -- icons ---------------------------------------------------------------------------------

        /// <summary>The same picture as linux/icons: a rounded square in the state's colour with a
        /// white fork (one link splitting in two), plus a clock (waiting) or "!" (problem) badge.</summary>
        static Icon DrawIcon(TrayIcon state, int size)
        {
            Color fill = state == TrayIcon.On ? Color.FromArgb(0x1f, 0x9d, 0x55)
                : state == TrayIcon.Wait ? Color.FromArgb(0x25, 0x63, 0xeb)
                : state == TrayIcon.Warn ? Color.FromArgb(0xd9, 0x77, 0x06)
                : Color.FromArgb(0x6b, 0x72, 0x80);
            float k = size / 22f;
            using (var bmp = new Bitmap(size, size))
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.Clear(Color.Transparent);
                using (var path = RoundRect(1 * k, 1 * k, 20 * k, 20 * k, 5 * k))
                using (var b = new SolidBrush(fill)) g.FillPath(b, path);
                using (var pen = new Pen(Color.White, 2.2f * k) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round })
                {
                    g.DrawLine(pen, 11 * k, 18 * k, 11 * k, 11 * k);
                    g.DrawLine(pen, 11 * k, 11 * k, 5.5f * k, 5.5f * k);
                    g.DrawLine(pen, 11 * k, 11 * k, 16.5f * k, 5.5f * k);
                }
                g.FillEllipse(Brushes.White, 3.9f * k, 3.9f * k, 3.2f * k, 3.2f * k);
                g.FillEllipse(Brushes.White, 14.9f * k, 3.9f * k, 3.2f * k, 3.2f * k);
                if (state == TrayIcon.Wait || state == TrayIcon.Warn)
                {
                    g.FillEllipse(Brushes.White, 12.8f * k, 12.8f * k, 8.4f * k, 8.4f * k);
                    using (var pen = new Pen(fill, 1.5f * k) { StartCap = LineCap.Round, EndCap = LineCap.Round })
                    {
                        if (state == TrayIcon.Wait)
                        {
                            g.DrawLine(pen, 17 * k, 14.8f * k, 17 * k, 17 * k);
                            g.DrawLine(pen, 17 * k, 17 * k, 18.6f * k, 18.2f * k);
                        }
                        else
                        {
                            g.DrawLine(pen, 17 * k, 14.6f * k, 17 * k, 17.6f * k);
                            g.DrawLine(pen, 17 * k, 19.1f * k, 17 * k, 19.4f * k);
                        }
                    }
                }
                return Icon.FromHandle(bmp.GetHicon());
            }
        }

        static GraphicsPath RoundRect(float x, float y, float w, float h, float r)
        {
            var p = new GraphicsPath();
            float d = r * 2;
            p.AddArc(x, y, d, d, 180, 90);
            p.AddArc(x + w - d, y, d, d, 270, 90);
            p.AddArc(x + w - d, y + h - d, d, d, 0, 90);
            p.AddArc(x, y + h - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { timer.Dispose(); icon.Dispose(); menu.Dispose(); ui.Dispose(); }
            base.Dispose(disposing);
        }
    }
}
