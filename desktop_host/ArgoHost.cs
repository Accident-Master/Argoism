// Thin native Windows desktop host for Argoism (WebView2 + integrated borderless title bar).
// Target compiler: .NET Framework 4.x csc.exe (C# 5 syntax for universal Windows buildability).
// Security invariants:
//   - Only navigates to exact loopback origin http://127.0.0.1:<port>/ui...
//   - Blocks external links, popups, file://, arbitrary scripts, and exposes NO shell/SQL/file API.
//   - Named pipe IPC is ACL-restricted to the current Windows user SID.
//   - Closing the window only exits this UI host; it never cancels or restarts research.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace Argoism.DesktopHost
{
    static class Native
    {
        public const int WM_NCCALCSIZE = 0x0083;
        public const int WM_NCHITTEST = 0x0084;
        public const int WM_NCACTIVATE = 0x0086;
        public const int WM_NCLBUTTONDOWN = 0x00A1;
        public const int WM_SYSCOMMAND = 0x0112;
        public const int WM_SETICON = 0x0080;
        public const int WM_DPICHANGED = 0x02E0;
        public const int WM_SIZE = 0x0005;
        public const int WM_WINDOWPOSCHANGING = 0x0046;
        public const int WM_GETMINMAXINFO = 0x0024;
        public const int SIZE_RESTORED = 0;
        public const int SIZE_MINIMIZED = 1;
        public const int SIZE_MAXIMIZED = 2;
        public const int SWP_NOSIZE = 0x0001;
        public const int SWP_NOMOVE = 0x0002;
        public const int WM_CLOSE = 0x0010;

        public const int ICON_SMALL = 0;
        public const int ICON_BIG = 1;
        public const int IMAGE_ICON = 1;
        public const int LR_LOADFROMFILE = 0x0010;
        public const int LR_SHARED = 0x8000;

        public const int SM_CXICON = 11;
        public const int SM_CYICON = 12;
        public const int SM_CXSMICON = 49;
        public const int SM_CYSMICON = 50;
        public const int SM_CXSIZEFRAME = 32;
        public const int SM_CYSIZEFRAME = 33;
        public const int SM_CXPADDEDBORDER = 92;

        public const int HTCAPTION = 2;
        public const int HTLEFT = 10;
        public const int HTRIGHT = 11;
        public const int HTTOP = 12;
        public const int HTTOPLEFT = 13;
        public const int HTTOPRIGHT = 14;
        public const int HTBOTTOM = 15;
        public const int HTBOTTOMLEFT = 16;
        public const int HTBOTTOMRIGHT = 17;

        public const int SC_RESTORE = 0xF120;
        public const int SC_MINIMIZE = 0xF020;
        public const int SC_MAXIMIZE = 0xF030;
        public const int SC_CLOSE = 0xF060;

        public const int SW_RESTORE = 9;
        public const int SW_SHOW = 5;
        public const int SW_MINIMIZE = 6;
        public const int SW_MAXIMIZE = 3;

        public const int WS_THICKFRAME = 0x00040000;
        public const int WS_CAPTION = 0x00C00000;
        public const int WS_MAXIMIZEBOX = 0x00010000;
        public const int WS_MINIMIZEBOX = 0x00020000;
        public const int WS_SYSMENU = 0x00080000;

        public const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        public const int DWMWA_BORDER_COLOR = 34;
        public const int DWMWA_CAPTION_COLOR = 35;
        public const int DWMWCP_ROUND = 2;
        public const int DWMWCP_DONOTROUND = 1;

        public const int MONITOR_DEFAULTTONEAREST = 2;
        public const int TPM_RIGHTBUTTON = 0x0002;
        public const int TPM_RETURNCMD = 0x0100;

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT { public int Left, Top, Right, Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X, Y; }

        [StructLayout(LayoutKind.Sequential)]
        public struct MARGINS { public int cxLeftWidth, cxRightWidth, cyTopHeight, cyBottomHeight; }

        [StructLayout(LayoutKind.Sequential)]
        public struct NCCALCSIZE_PARAMS
        {
            public RECT rgrc0, rgrc1, rgrc2;
            public IntPtr lppos;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct MONITORINFO
        {
            public int cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public int dwFlags;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct WINDOWPOS
        {
            public IntPtr hwnd;
            public IntPtr hwndInsertAfter;
            public int x, y, cx, cy;
            public int flags;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct MINMAXINFO
        {
            public POINT ptReserved;
            public POINT ptMaxSize;
            public POINT ptMaxPosition;
            public POINT ptMinTrackSize;
            public POINT ptMaxTrackSize;
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        public static extern int SetCurrentProcessExplicitAppUserModelID(string AppID);

        [DllImport("user32.dll")]
        public static extern bool IsZoomed(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        public static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool BringWindowToTop(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll")]
        public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);

        [DllImport("user32.dll")]
        public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

        [DllImport("kernel32.dll")]
        public static extern uint GetCurrentThreadId();

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        public static extern IntPtr GetModuleHandle(string lpModuleName);

        [DllImport("user32.dll")]
        public static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        public static extern IntPtr SendMessage(IntPtr hWnd, int Msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool PostMessage(IntPtr hWnd, int Msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern IntPtr MonitorFromWindow(IntPtr hwnd, int dwFlags);

        [DllImport("user32.dll")]
        public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);

        [DllImport("user32.dll")]
        public static extern uint GetDpiForWindow(IntPtr hwnd);

        [DllImport("user32.dll")]
        public static extern int GetSystemMetricsForDpi(int nIndex, uint dpi);

        [DllImport("user32.dll")]
        public static extern int GetSystemMetrics(int nIndex);

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr LoadImage(IntPtr hinst, string lpszName, int uType, int cxDesired, int cyDesired, int fuLoad);

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr LoadImage(IntPtr hinst, IntPtr lpszName, int uType, int cxDesired, int cyDesired, int fuLoad);

        [DllImport("user32.dll")]
        public static extern bool DestroyIcon(IntPtr hIcon);

        [DllImport("user32.dll")]
        public static extern IntPtr GetSystemMenu(IntPtr hWnd, bool bRevert);

        [DllImport("user32.dll")]
        public static extern int TrackPopupMenu(IntPtr hMenu, int uFlags, int x, int y, int nReserved, IntPtr hWnd, IntPtr prcRect);

        [DllImport("user32.dll")]
        public static extern bool EnableMenuItem(IntPtr hMenu, int uIDEnableItem, int uEnable);

        [DllImport("user32.dll")]
        public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

        [DllImport("user32.dll")]
        public static extern bool MoveWindow(IntPtr hWnd, int X, int Y, int nWidth, int nHeight, bool bRepaint);

        [DllImport("user32.dll")]
        public static extern bool AllowSetForegroundWindow(int dwProcessId);

        [DllImport("dwmapi.dll")]
        public static extern int DwmExtendFrameIntoClientArea(IntPtr hWnd, ref MARGINS pMarInset);

        [DllImport("dwmapi.dll")]
        public static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    }

    sealed class HostConfig
    {
        public string Url = "";
        public string InstanceId = "";
        public string WindowSessionId = "";
        public string Profile = "helium";
        public string UserDataDir = "";
        public string IconPath = "";
        public string Title = "Argoism";
        public int Port = 0;
        public int Width = 1440;
        public int Height = 920;
        public bool ActivateOnly = false;
        public bool ProbeOnly = false;
        public bool DevTools = false;
        public string BuildSha = "";
        public string PipeName { get { return "Argoism.Host." + InstanceId + "." + WindowSessionId; } }
        public string AumId { get { return "Argoism.Desktop." + SanitizeId(Profile); } }

        private static string SanitizeId(string s)
        {
            if (string.IsNullOrEmpty(s)) return "Default";
            StringBuilder sb = new StringBuilder();
            foreach (char c in s)
            {
                if (char.IsLetterOrDigit(c) || c == '-' || c == '_') sb.Append(c);
            }
            return sb.Length > 0 ? sb.ToString() : "Default";
        }
    }

    sealed class ArgoForm : Form
    {
        private readonly HostConfig _cfg;
        private readonly string _allowedOrigin;
        private readonly WebView2 _web;
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();
        private IntPtr _bigIcon = IntPtr.Zero;
        private IntPtr _smallIcon = IntPtr.Zero;
        private int _bigIconPx = 0;
        private int _smallIconPx = 0;
        private uint _currentDpi = 96;
        private string _iconSource = "embedded";
        private bool _windowActive = true;
        private bool _ready = false;
        private string _currentUrl = "";
        private CancellationTokenSource _pipeCts;
        private Rectangle _normalWindowBounds = Rectangle.Empty;
        private bool _wasMaximized = false;
        private bool _wasMinimized = false;
        private bool _restoringNormalBounds = false;
        private bool _handleReady = false;
        private bool _hasCapturedNormal = false;
        private bool _inSizeMove = false;

        private const int CONTROLS_WIDTH_CSS = 138;
        private const int TOP_HEIGHT_CSS = 50;
        private const int MIN_WIDTH_LOGICAL = 920;
        private const int MIN_HEIGHT_LOGICAL = 620;

        public ArgoForm(HostConfig cfg)
        {
            _cfg = cfg;
            _allowedOrigin = "http://127.0.0.1:" + cfg.Port;
            _currentUrl = cfg.Url;

            this.Text = string.IsNullOrEmpty(cfg.Title) ? "Argoism" : cfg.Title;
            this.BackColor = Color.FromArgb(245, 246, 249); // #F5F6F9 matches --rail
            this.StartPosition = FormStartPosition.CenterScreen;
            this.FormBorderStyle = FormBorderStyle.Sizable;
            this.ControlBox = true;
            this.MinimizeBox = true;
            this.MaximizeBox = true;
            this.ShowIcon = true;
            this.ShowInTaskbar = true;
            this.AutoScaleMode = AutoScaleMode.None;
            this.MinimumSize = new Size(MIN_WIDTH_LOGICAL, MIN_HEIGHT_LOGICAL);
            this.Size = new Size(cfg.Width, cfg.Height);

            // Prevent WinForms from ever applying its built-in Mondrian DefaultIcon.
            try
            {
                string icoCandidate = !string.IsNullOrEmpty(cfg.IconPath) && File.Exists(cfg.IconPath)
                    ? cfg.IconPath
                    : Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "argoism.ico");
                if (File.Exists(icoCandidate))
                {
                    cfg.IconPath = icoCandidate;
                    this.Icon = new Icon(icoCandidate);
                }
                else
                {
                    this.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                }
            }
            catch { }

            _web = new WebView2();
            _web.Dock = DockStyle.Fill;
            _web.DefaultBackgroundColor = Color.FromArgb(245, 246, 249);
            this.Controls.Add(_web);

            this.Load += OnFormLoad;
            this.Shown += delegate { ApplyWindowIcons(_currentDpi); };
            this.Activated += delegate { _windowActive = true; PushHostState(); };
            this.Deactivate += delegate { _windowActive = false; PushHostState(); };
            this.Move += delegate { if (_inSizeMove) CaptureNormalBoundsIfNormal(); };
            this.ResizeBegin += delegate { _inSizeMove = true; };
            this.ResizeEnd += delegate { _inSizeMove = false; CaptureNormalBoundsIfNormal(); };
            this.Resize += delegate { PushHostState(); };
            this.FormClosed += OnFormClosed;
        }

        // Because WM_NCCALCSIZE eliminates the standard caption and frame borders,
        // WinForms' default AdjustWindowRectEx adds +22x56 px (at 144 DPI) on every
        // maximize -> restore cycle. Return clientSize verbatim, intercept restore
        // WINDOWPOS before paint, and verify saved outer bounds on SIZE_RESTORED.
        protected override Size SizeFromClientSize(Size clientSize)
        {
            return clientSize;
        }

        private void CaptureNormalBoundsIfNormal()
        {
            if (!_handleReady || _restoringNormalBounds || _wasMaximized || !this.IsHandleCreated) return;
            if (Native.IsZoomed(this.Handle) || Native.IsIconic(this.Handle)) return;
            Native.RECT wr;
            if (!Native.GetWindowRect(this.Handle, out wr)) return;
            int w = wr.Right - wr.Left;
            int h = wr.Bottom - wr.Top;
            if (w >= 400 && h >= 360 && wr.Left > -10000 && wr.Top > -10000)
            {
                _normalWindowBounds = new Rectangle(wr.Left, wr.Top, w, h);
                _hasCapturedNormal = true;
            }
        }

        private void RestoreExactNormalBoundsIfDrifted()
        {
            if (!_hasCapturedNormal || _restoringNormalBounds || !this.IsHandleCreated) return;
            if (Native.IsZoomed(this.Handle) || Native.IsIconic(this.Handle)) return;
            Native.RECT wr;
            if (!Native.GetWindowRect(this.Handle, out wr)) return;
            int curW = wr.Right - wr.Left;
            int curH = wr.Bottom - wr.Top;
            if (wr.Left != _normalWindowBounds.Left || wr.Top != _normalWindowBounds.Top
                || curW != _normalWindowBounds.Width || curH != _normalWindowBounds.Height)
            {
                _restoringNormalBounds = true;
                try
                {
                    Native.MoveWindow(
                        this.Handle,
                        _normalWindowBounds.Left,
                        _normalWindowBounds.Top,
                        _normalWindowBounds.Width,
                        _normalWindowBounds.Height,
                        true
                    );
                }
                finally
                {
                    _restoringNormalBounds = false;
                }
            }
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.Style |= Native.WS_THICKFRAME | Native.WS_CAPTION | Native.WS_MAXIMIZEBOX | Native.WS_MINIMIZEBOX | Native.WS_SYSMENU;
                return cp;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try { _currentDpi = Native.GetDpiForWindow(this.Handle); }
            catch { _currentDpi = 96; }
            if (_currentDpi == 0) _currentDpi = 96;

            // Scale initial logical dimensions onto current monitor DPI and clamp to work area.
            double scale = _currentDpi / 96.0;
            Native.MONITORINFO mi = new Native.MONITORINFO();
            mi.cbSize = Marshal.SizeOf(mi);
            IntPtr mon = Native.MonitorFromWindow(this.Handle, Native.MONITOR_DEFAULTTONEAREST);
            if (mon != IntPtr.Zero && Native.GetMonitorInfo(mon, ref mi))
            {
                int workW = mi.rcWork.Right - mi.rcWork.Left;
                int workH = mi.rcWork.Bottom - mi.rcWork.Top;
                int w = Math.Min((int)Math.Round(_cfg.Width * scale), Math.Max(400, workW - 24));
                int h = Math.Min((int)Math.Round(_cfg.Height * scale), Math.Max(360, workH - 24));
                int x = mi.rcWork.Left + (workW - w) / 2;
                int y = mi.rcWork.Top + (workH - h) / 2;
                Native.MoveWindow(this.Handle, x, y, w, h, false);
                _normalWindowBounds = new Rectangle(x, y, w, h);
                _hasCapturedNormal = true;
            }
            _handleReady = true;
            ApplyDwmChrome();
            ApplyWindowIcons(_currentDpi);
            StartPipeServer();
        }

        private void ApplyDwmChrome()
        {
            try
            {
                // Keep subtle 1px bottom margin so DWM draws the native shadow + outer border without painting a blue caption bar.
                Native.MARGINS m = new Native.MARGINS { cxLeftWidth = 0, cxRightWidth = 0, cyTopHeight = 0, cyBottomHeight = 1 };
                Native.DwmExtendFrameIntoClientArea(this.Handle, ref m);
            }
            catch { }
            try
            {
                int roundPref = Native.DWMWCP_ROUND;
                Native.DwmSetWindowAttribute(this.Handle, Native.DWMWA_WINDOW_CORNER_PREFERENCE, ref roundPref, 4);
                // Match #F5F6F9 rail and #D6D9E0 subtle outer border (COLORREF = 0x00BBGGRR)
                int captionColor = 0x00F9F6F5;
                Native.DwmSetWindowAttribute(this.Handle, Native.DWMWA_CAPTION_COLOR, ref captionColor, 4);
                int borderColor = 0x00E0D9D6;
                Native.DwmSetWindowAttribute(this.Handle, Native.DWMWA_BORDER_COLOR, ref borderColor, 4);
            }
            catch { }
        }

        private void ApplyWindowIcons(uint dpi)
        {
            int cxBig, cyBig, cxSmall, cySmall;
            try
            {
                cxBig = Native.GetSystemMetricsForDpi(Native.SM_CXICON, dpi);
                cyBig = Native.GetSystemMetricsForDpi(Native.SM_CYICON, dpi);
                cxSmall = Native.GetSystemMetricsForDpi(Native.SM_CXSMICON, dpi);
                cySmall = Native.GetSystemMetricsForDpi(Native.SM_CYSMICON, dpi);
            }
            catch
            {
                cxBig = Native.GetSystemMetrics(Native.SM_CXICON);
                cyBig = Native.GetSystemMetrics(Native.SM_CYICON);
                cxSmall = Native.GetSystemMetrics(Native.SM_CXSMICON);
                cySmall = Native.GetSystemMetrics(Native.SM_CYSMICON);
            }
            if (cxBig <= 0) cxBig = 32;
            if (cyBig <= 0) cyBig = 32;
            if (cxSmall <= 0) cxSmall = 16;
            if (cySmall <= 0) cySmall = 16;

            IntPtr newBig = IntPtr.Zero;
            IntPtr newSmall = IntPtr.Zero;
            string src = "none";

            // Load exact DPI-matched frames directly from the multi-resolution ICO file (fallback: embedded #32512).
            if (!string.IsNullOrEmpty(_cfg.IconPath) && File.Exists(_cfg.IconPath))
            {
                newBig = Native.LoadImage(IntPtr.Zero, _cfg.IconPath, Native.IMAGE_ICON, cxBig, cyBig, Native.LR_LOADFROMFILE);
                newSmall = Native.LoadImage(IntPtr.Zero, _cfg.IconPath, Native.IMAGE_ICON, cxSmall, cySmall, Native.LR_LOADFROMFILE);
                if (newBig != IntPtr.Zero && newSmall != IntPtr.Zero) src = "ico_file:" + Path.GetFileName(_cfg.IconPath);
            }
            if (newBig == IntPtr.Zero || newSmall == IntPtr.Zero)
            {
                try
                {
                    IntPtr hMod = Native.GetModuleHandle(null);
                    IntPtr idMain = new IntPtr(32512);
                    if (newBig == IntPtr.Zero) newBig = Native.LoadImage(hMod, idMain, Native.IMAGE_ICON, cxBig, cyBig, 0);
                    if (newSmall == IntPtr.Zero) newSmall = Native.LoadImage(hMod, idMain, Native.IMAGE_ICON, cxSmall, cySmall, 0);
                    if (src == "none" && (newBig != IntPtr.Zero || newSmall != IntPtr.Zero)) src = "embedded_exe_rc_32512";
                }
                catch { }
            }

            if (newBig != IntPtr.Zero)
            {
                Native.SendMessage(this.Handle, Native.WM_SETICON, new IntPtr(Native.ICON_BIG), newBig);
                if (_bigIcon != IntPtr.Zero) Native.DestroyIcon(_bigIcon);
                _bigIcon = newBig;
                _bigIconPx = cxBig;
            }
            if (newSmall != IntPtr.Zero)
            {
                Native.SendMessage(this.Handle, Native.WM_SETICON, new IntPtr(Native.ICON_SMALL), newSmall);
                if (_smallIcon != IntPtr.Zero) Native.DestroyIcon(_smallIcon);
                _smallIcon = newSmall;
                _smallIconPx = cxSmall;
            }
            _iconSource = src;
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Native.WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                if (Native.IsZoomed(this.Handle))
                {
                    Native.NCCALCSIZE_PARAMS ncp = (Native.NCCALCSIZE_PARAMS)Marshal.PtrToStructure(m.LParam, typeof(Native.NCCALCSIZE_PARAMS));
                    Native.MONITORINFO mi = new Native.MONITORINFO();
                    mi.cbSize = Marshal.SizeOf(mi);
                    IntPtr mon = Native.MonitorFromWindow(this.Handle, Native.MONITOR_DEFAULTTONEAREST);
                    if (mon != IntPtr.Zero && Native.GetMonitorInfo(mon, ref mi))
                    {
                        ncp.rgrc0 = mi.rcWork;
                        Marshal.StructureToPtr(ncp, m.LParam, false);
                    }
                }
                m.Result = IntPtr.Zero;
                return;
            }

            if (m.Msg == Native.WM_NCACTIVATE)
            {
                // Returning true with lParam=-1 suppresses legacy non-client blue caption bar repainting on focus change.
                m.Result = new IntPtr(1);
                return;
            }

            if (m.Msg == Native.WM_GETMINMAXINFO)
            {
                base.WndProc(ref m);
                try
                {
                    Native.MINMAXINFO mmi = (Native.MINMAXINFO)Marshal.PtrToStructure(m.LParam, typeof(Native.MINMAXINFO));
                    Native.MONITORINFO mi = new Native.MONITORINFO();
                    mi.cbSize = Marshal.SizeOf(mi);
                    IntPtr mon = Native.MonitorFromWindow(this.Handle, Native.MONITOR_DEFAULTTONEAREST);
                    if (mon != IntPtr.Zero && Native.GetMonitorInfo(mon, ref mi))
                    {
                        mmi.ptMaxPosition.X = mi.rcWork.Left - mi.rcMonitor.Left;
                        mmi.ptMaxPosition.Y = mi.rcWork.Top - mi.rcMonitor.Top;
                        mmi.ptMaxSize.X = mi.rcWork.Right - mi.rcWork.Left;
                        mmi.ptMaxSize.Y = mi.rcWork.Bottom - mi.rcWork.Top;
                    }
                    double sc = _currentDpi / 96.0;
                    mmi.ptMinTrackSize.X = (int)Math.Round(MIN_WIDTH_LOGICAL * sc);
                    mmi.ptMinTrackSize.Y = (int)Math.Round(MIN_HEIGHT_LOGICAL * sc);
                    Marshal.StructureToPtr(mmi, m.LParam, true);
                }
                catch { }
                return;
            }

            if (m.Msg == Native.WM_SYSCOMMAND)
            {
                int cmd = m.WParam.ToInt32() & 0xFFF0;
                if (cmd == Native.SC_MAXIMIZE)
                {
                    CaptureNormalBoundsIfNormal();
                    _wasMaximized = true;
                }
                else if (cmd == Native.SC_MINIMIZE)
                {
                    CaptureNormalBoundsIfNormal();
                    _wasMinimized = true;
                }
            }

            if (m.Msg == Native.WM_WINDOWPOSCHANGING && (_wasMaximized || _wasMinimized) && _hasCapturedNormal && !_restoringNormalBounds)
            {
                try
                {
                    Native.WINDOWPOS wp = (Native.WINDOWPOS)Marshal.PtrToStructure(m.LParam, typeof(Native.WINDOWPOS));
                    bool moving = (wp.flags & Native.SWP_NOMOVE) == 0;
                    bool sizing = (wp.flags & Native.SWP_NOSIZE) == 0;
                    if (sizing && !Native.IsZoomed(this.Handle) && !Native.IsIconic(this.Handle))
                    {
                        wp.cx = _normalWindowBounds.Width;
                        wp.cy = _normalWindowBounds.Height;
                        if (moving)
                        {
                            wp.x = _normalWindowBounds.Left;
                            wp.y = _normalWindowBounds.Top;
                        }
                        Marshal.StructureToPtr(wp, m.LParam, false);
                    }
                }
                catch { }
            }

            if (m.Msg == Native.WM_SIZE)
            {
                int sizeKind = m.WParam.ToInt32();
                if (sizeKind == Native.SIZE_MAXIMIZED)
                {
                    _wasMaximized = true;
                    _wasMinimized = false;
                }
                else if (sizeKind == Native.SIZE_MINIMIZED)
                {
                    _wasMinimized = true;
                }
                else if (sizeKind == Native.SIZE_RESTORED && (_wasMaximized || _wasMinimized) && !_restoringNormalBounds)
                {
                    _wasMaximized = false;
                    _wasMinimized = false;
                    base.WndProc(ref m);
                    RestoreExactNormalBoundsIfDrifted();
                    this.BeginInvoke((MethodInvoker)delegate { RestoreExactNormalBoundsIfDrifted(); });
                    return;
                }
            }

            if (m.Msg == Native.WM_DPICHANGED)
            {
                uint newDpi = (uint)(m.WParam.ToInt64() & 0xFFFF);
                if (newDpi > 0)
                {
                    _currentDpi = newDpi;
                    Native.RECT suggested = (Native.RECT)Marshal.PtrToStructure(m.LParam, typeof(Native.RECT));
                    Native.MoveWindow(this.Handle, suggested.Left, suggested.Top, suggested.Right - suggested.Left, suggested.Bottom - suggested.Top, true);
                    if (!Native.IsZoomed(this.Handle) && !Native.IsIconic(this.Handle))
                    {
                        _normalWindowBounds = new Rectangle(suggested.Left, suggested.Top, suggested.Right - suggested.Left, suggested.Bottom - suggested.Top);
                        _hasCapturedNormal = true;
                    }
                    ApplyWindowIcons(newDpi);
                    PushHostState();
                }
                m.Result = IntPtr.Zero;
                return;
            }

            base.WndProc(ref m);
        }

        private async void OnFormLoad(object sender, EventArgs e)
        {
                string exchange = Environment.GetEnvironmentVariable("ARGO_NATIVE_BOOT");
                Environment.SetEnvironmentVariable("ARGO_NATIVE_BOOT", null);

            try
            {
                if (!string.IsNullOrEmpty(_cfg.UserDataDir))
                {
                    Directory.CreateDirectory(_cfg.UserDataDir);
                }
                CoreWebView2EnvironmentOptions opts = new CoreWebView2EnvironmentOptions();
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, _cfg.UserDataDir, opts);
                await _web.EnsureCoreWebView2Async(env);

                CoreWebView2 wv = _web.CoreWebView2;
                CoreWebView2Settings st = wv.Settings;
                st.IsNonClientRegionSupportEnabled = true;
                st.IsStatusBarEnabled = false;
                st.AreDefaultContextMenusEnabled = true;
                st.AreDevToolsEnabled = _cfg.DevTools;
                st.IsZoomControlEnabled = true;
                st.AreBrowserAcceleratorKeysEnabled = true;
                st.IsPasswordAutosaveEnabled = false;
                st.IsGeneralAutofillEnabled = false;

                if (!String.IsNullOrEmpty(exchange)) {
                    wv.AddWebResourceRequestedFilter(_allowedOrigin + "/api/v1/account/*", CoreWebView2WebResourceContext.All);
                    wv.WebResourceRequested += delegate(object o, CoreWebView2WebResourceRequestedEventArgs req62) {
                        if (IsAllowedUrl(wv.Source) && req62.Request.Uri.StartsWith(_allowedOrigin+"/api/v1/account/",StringComparison.Ordinal)
                            && wv.Source.Contains("window="+_cfg.WindowSessionId) && wv.Source.Contains("instance="+_cfg.InstanceId))
                            req62.Request.Headers.SetHeader("X-Argo-Native", exchange);
                    };
                }
                wv.NavigationStarting += OnNavigationStarting;
                wv.NewWindowRequested += OnNewWindowRequested;
                wv.WebMessageReceived += OnWebMessageReceived;
                wv.DocumentTitleChanged += delegate
                {
                    string t = wv.DocumentTitle;
                    if (!string.IsNullOrEmpty(t)) this.Text = t;
                };
                wv.NavigationCompleted += delegate(object s2, CoreWebView2NavigationCompletedEventArgs args)
                {
                    _ready = args.IsSuccess;
                    PushHostState();
                    if (!args.IsSuccess && args.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled)
                    {
                        ShowOfflineFallback(args.WebErrorStatus.ToString());
                    }
                };

                string bootScript =
                    "(function(){" +
                    "window.__argoHost={kind:'webview2',controlsWidth:" + CONTROLS_WIDTH_CSS + ",topHeight:" + TOP_HEIGHT_CSS + ",version:'1.0'};" +
                    "function applyChrome(){" +
                    "document.documentElement.classList.add('argo-native-host');" +
                    "document.documentElement.style.setProperty('--host-controls-w','" + CONTROLS_WIDTH_CSS + "px');" +
                    "document.documentElement.style.setProperty('--host-top-h','" + TOP_HEIGHT_CSS + "px');" +
                    "}if(document.documentElement)applyChrome();else document.addEventListener('DOMContentLoaded',applyChrome,{once:true});" +
                    "if(!window.__argoHostBound){window.__argoHostBound=true;" +
                    "window.__argoHostCall=function(payload){try{window.chrome.webview.postMessage(payload);}catch(e){}};" +
                    "}" +
                    "})();";
                await wv.AddScriptToExecuteOnDocumentCreatedAsync(bootScript);

                wv.Navigate(_cfg.Url);
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "无法初始化 WebView2 桌面宿主：" + ex.Message + "\n可通过 --host chrome 使用降级模式。",
                    "Argoism",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                Environment.ExitCode = 20;
                this.Close();
            }
        }

        private bool IsAllowedUrl(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return false;
            Uri u;
            if (!Uri.TryCreate(raw, UriKind.Absolute, out u)) return false;
            if (u.Scheme != "http") return false;
            if (!string.Equals(u.Host, "127.0.0.1", StringComparison.OrdinalIgnoreCase)) return false;
            if (u.Port != _cfg.Port) return false;
            return u.AbsolutePath == "/ui" || u.AbsolutePath.StartsWith("/ui/", StringComparison.OrdinalIgnoreCase);
        }

        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            if (e.Uri != null && e.Uri.StartsWith("data:text/html", StringComparison.OrdinalIgnoreCase))
            {
                return; // local offline error screen only
            }
            if (!IsAllowedUrl(e.Uri))
            {
                e.Cancel = true;
            }
            else
            {
                _currentUrl = e.Uri;
            }
        }

        private void OnNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            // Never open arbitrary popups or external browsers from the workbench.
            e.Handled = true;
        }

        private void OnWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            // Enforce exact origin check on every bridge call.
            string src = e.Source ?? "";
            if (!src.StartsWith(_allowedOrigin + "/ui", StringComparison.OrdinalIgnoreCase) && !src.StartsWith("data:text/html", StringComparison.OrdinalIgnoreCase))
            {
                return;
            }
            Dictionary<string, object> msg;
            try
            {
                msg = _json.Deserialize<Dictionary<string, object>>(e.WebMessageAsJson);
            }
            catch
            {
                return;
            }
            if (msg == null || !msg.ContainsKey("type")) return;
            string type = Convert.ToString(msg["type"]);
            if (type == "window_control")
            {
                string action = msg.ContainsKey("action") ? Convert.ToString(msg["action"]) : "";
                if (action == "minimize")
                {
                    Native.ShowWindow(this.Handle, Native.SW_MINIMIZE);
                }
                else if (action == "toggle_maximize")
                {
                    bool zoomed = Native.IsZoomed(this.Handle);
                    if (!zoomed)
                    {
                        CaptureNormalBoundsIfNormal();
                        _wasMaximized = true;
                    }
                    Native.ShowWindow(this.Handle, zoomed ? Native.SW_RESTORE : Native.SW_MAXIMIZE);
                    if (zoomed)
                    {
                        _wasMaximized = false;
                        RestoreExactNormalBoundsIfDrifted();
                    }
                    PushHostState();
                }
                else if (action == "close")
                {
                    this.Close();
                }
                else if (action == "start_drag")
                {
                    Native.ReleaseCapture();
                    Native.SendMessage(this.Handle, Native.WM_NCLBUTTONDOWN, new IntPtr(Native.HTCAPTION), IntPtr.Zero);
                }
                else if (action == "system_menu")
                {
                    ShowSystemMenuAtCursor();
                }
                else if (action == "reload")
                {
                    if (_web.CoreWebView2 != null && IsAllowedUrl(_cfg.Url))
                        _web.CoreWebView2.Navigate(_cfg.Url);
                }
            }
            else if (type == "ui_ready")
            {
                PushHostState();
            }
        }

        private void ShowSystemMenuAtCursor()
        {
            IntPtr hMenu = Native.GetSystemMenu(this.Handle, false);
            if (hMenu == IntPtr.Zero) return;
            bool zoomed = Native.IsZoomed(this.Handle);
            Native.EnableMenuItem(hMenu, Native.SC_RESTORE, zoomed ? 0 : 1);
            Native.EnableMenuItem(hMenu, Native.SC_MAXIMIZE, zoomed ? 1 : 0);
            Point pt = Cursor.Position;
            int cmd = Native.TrackPopupMenu(hMenu, Native.TPM_RIGHTBUTTON | Native.TPM_RETURNCMD, pt.X, pt.Y, 0, this.Handle, IntPtr.Zero);
            if (cmd > 0)
            {
                Native.PostMessage(this.Handle, Native.WM_SYSCOMMAND, new IntPtr(cmd), IntPtr.Zero);
            }
        }

        private void PushHostState()
        {
            try
            {
                if (_web == null || _web.CoreWebView2 == null) return;
                bool zoomed = Native.IsZoomed(this.Handle);
                Dictionary<string, object> payload = new Dictionary<string, object>();
                payload["type"] = "host_state";
                payload["maximized"] = zoomed;
                payload["active"] = _windowActive;
                payload["dpi"] = _currentDpi;
                payload["controlsWidth"] = CONTROLS_WIDTH_CSS;
                payload["topHeight"] = TOP_HEIGHT_CSS;
                string json = _json.Serialize(payload);
                _web.CoreWebView2.PostWebMessageAsJson(json);
            }
            catch { }
        }

        private void ShowOfflineFallback(string status)
        {
            string safe = System.Net.WebUtility.HtmlEncode(status ?? "DISCONNECTED");
            string html =
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><style>" +
                "*{box-sizing:border-box}body{margin:0;font-family:'Segoe UI','Microsoft YaHei',sans-serif;background:#fcfcfd;color:#191b20}" +
                ".bar{height:50px;background:#f5f6f9;border-bottom:1px solid #e4e5e8;display:flex;align-items:center;padding-left:16px;app-region:drag;-webkit-app-region:drag;user-select:none}" +
                ".bar b{font-weight:600;font-size:15px}.cap{margin-left:auto;display:flex;height:100%;app-region:no-drag;-webkit-app-region:no-drag}" +
                ".cap button{width:46px;height:100%;border:0;background:transparent;cursor:pointer;font-size:14px;color:#191b20}" +
                ".cap button:hover{background:#e7eaf1}.cap .x:hover{background:#c42b1c;color:#fff}" +
                ".box{max-width:520px;margin:96px auto;padding:24px}.btn{margin-top:16px;padding:8px 16px;border-radius:8px;border:1px solid #2855e8;background:#2855e8;color:#fff;cursor:pointer;font:inherit}" +
                "</style></head><body>" +
                "<div class='bar'><b>Argoism</b><div class='cap'>" +
                "<button aria-label='最小化' onclick=\"chrome.webview.postMessage({type:'window_control',action:'minimize'})\">&#x2212;</button>" +
                "<button aria-label='最大化' onclick=\"chrome.webview.postMessage({type:'window_control',action:'toggle_maximize'})\">&#x25A1;</button>" +
                "<button class='x' aria-label='关闭' onclick=\"chrome.webview.postMessage({type:'window_control',action:'close'})\">&#x2715;</button>" +
                "</div></div>" +
                "<div class='box'><h2>暂未连接到本机 Argoism 服务</h2><p>原因：" + safe + "。关闭此窗口不会取消或重启后台研究。</p>" +
                "<button class='btn' onclick=\"chrome.webview.postMessage({type:'window_control',action:'reload'})\">重新连接</button></div></body></html>";
            try { _web.CoreWebView2.NavigateToString(html); } catch { }
        }

        private void ActivateAndRoute(string targetUrl)
        {
            if (this.IsDisposed) return;
            if (Native.IsIconic(this.Handle))
            {
                Native.ShowWindow(this.Handle, Native.SW_RESTORE);
                _wasMinimized = false;
                if (!Native.IsZoomed(this.Handle)) RestoreExactNormalBoundsIfDrifted();
            }
            else if (!this.Visible)
            {
                Native.ShowWindow(this.Handle, Native.SW_SHOW);
            }
            IntPtr fg = Native.GetForegroundWindow();
            uint dummyPid;
            uint fgThread = fg != IntPtr.Zero ? Native.GetWindowThreadProcessId(fg, out dummyPid) : 0;
            uint myThread = Native.GetCurrentThreadId();
            if (fgThread != 0 && fgThread != myThread)
            {
                Native.AttachThreadInput(myThread, fgThread, true);
                Native.BringWindowToTop(this.Handle);
                Native.SetForegroundWindow(this.Handle);
                Native.AttachThreadInput(myThread, fgThread, false);
            }
            else
            {
                Native.BringWindowToTop(this.Handle);
                Native.SetForegroundWindow(this.Handle);
            }
            this.Activate();

            if (!string.IsNullOrEmpty(targetUrl) && IsAllowedUrl(targetUrl) && _web.CoreWebView2 != null)
            {
                // Activation is explicit. Reattach even if the user has since browsed to another tab.
                _currentUrl = targetUrl;
                _web.CoreWebView2.PostWebMessageAsString(targetUrl);
            }
            PushHostState();
        }

        private Dictionary<string, object> BuildProbeInfo()
        {
            Native.RECT wr;
            Native.GetWindowRect(this.Handle, out wr);
            Dictionary<string, object> d = new Dictionary<string, object>();
            d["ok"] = true;
            d["host"] = "webview2";
            d["pid"] = System.Diagnostics.Process.GetCurrentProcess().Id;
            d["hwnd"] = this.Handle.ToInt64();
            d["visible"] = this.Visible && !Native.IsIconic(this.Handle);
            d["minimized"] = Native.IsIconic(this.Handle);
            d["maximized"] = Native.IsZoomed(this.Handle);
            d["focused"] = Native.GetForegroundWindow() == this.Handle;
            d["active"] = _windowActive;
            d["ready"] = _ready;
            d["dpi"] = _currentDpi;
            d["icon_big_px"] = _bigIconPx;
            d["icon_small_px"] = _smallIconPx;
            d["icon_source"] = _iconSource;
            d["aumid"] = _cfg.AumId;
            d["title"] = this.Text;
            d["url"] = _currentUrl;
            d["build_sha256"] = _cfg.BuildSha;
            d["instance_id"] = _cfg.InstanceId;
            d["window_session_id"] = _cfg.WindowSessionId;
            d["bounds"] = new Dictionary<string, int> {
                { "left", wr.Left }, { "top", wr.Top }, { "right", wr.Right }, { "bottom", wr.Bottom },
                { "width", wr.Right - wr.Left }, { "height", wr.Bottom - wr.Top }
            };
            return d;
        }

        private PipeSecurity BuildCurrentUserPipeSecurity()
        {
            PipeSecurity ps = new PipeSecurity();
            WindowsIdentity id = WindowsIdentity.GetCurrent();
            ps.AddAccessRule(new PipeAccessRule(id.User, PipeAccessRights.FullControl, AccessControlType.Allow));
            return ps;
        }

        private void StartPipeServer()
        {
            _pipeCts = new CancellationTokenSource();
            CancellationToken ct = _pipeCts.Token;
            Thread t = new Thread(delegate()
            {
                while (!ct.IsCancellationRequested)
                {
                    NamedPipeServerStream pipe = null;
                    try
                    {
                        pipe = new NamedPipeServerStream(
                            _cfg.PipeName,
                            PipeDirection.InOut,
                            4,
                            PipeTransmissionMode.Byte,
                            PipeOptions.Asynchronous,
                            4096,
                            4096,
                            BuildCurrentUserPipeSecurity()
                        );
                        IAsyncResult ar = pipe.BeginWaitForConnection(null, null);
                        int waitIdx = WaitHandle.WaitAny(new WaitHandle[] { ar.AsyncWaitHandle, ct.WaitHandle });
                        if (waitIdx == 1 || ct.IsCancellationRequested)
                        {
                            pipe.Dispose();
                            break;
                        }
                        pipe.EndWaitForConnection(ar);

                        StreamReader sr = new StreamReader(pipe, Encoding.UTF8, false, 4096, true);
                        StreamWriter sw = new StreamWriter(pipe, new UTF8Encoding(false), 4096, true);
                        string line = sr.ReadLine();
                        Dictionary<string, object> resp = new Dictionary<string, object>();
                        resp["ok"] = false;
                        if (!string.IsNullOrEmpty(line))
                        {
                            Dictionary<string, object> req = _json.Deserialize<Dictionary<string, object>>(line);
                            string op = req != null && req.ContainsKey("op") ? Convert.ToString(req["op"]) : "";
                            string rInst = req != null && req.ContainsKey("instance_id") ? Convert.ToString(req["instance_id"]) : "";
                            string rWin = req != null && req.ContainsKey("window_session_id") ? Convert.ToString(req["window_session_id"]) : "";
                            if (rInst != _cfg.InstanceId || rWin != _cfg.WindowSessionId)
                            {
                                resp["error_code"] = "WINDOW_BINDING_MISMATCH";
                            }
                            else if (op == "probe")
                            {
                                resp = InvokeOnUi(delegate { return BuildProbeInfo(); });
                            }
                            else if (op == "activate")
                            {
                                string nextUrl = req.ContainsKey("url") ? Convert.ToString(req["url"]) : "";
                                resp = InvokeOnUi(delegate
                                {
                                    ActivateAndRoute(nextUrl);
                                    return BuildProbeInfo();
                                });
                            }
                            else if (op == "close")
                            {
                                resp["ok"] = true;
                                this.BeginInvoke((MethodInvoker)delegate { this.Close(); });
                            }
                            else if (op == "resize")
                            {
                                int rw = req.ContainsKey("width") ? Convert.ToInt32(req["width"]) : 0;
                                int rh = req.ContainsKey("height") ? Convert.ToInt32(req["height"]) : 0;
                                string rmode = req.ContainsKey("mode") ? Convert.ToString(req["mode"]) : "";
                                resp = InvokeOnUi(delegate
                                {
                                    if (rmode == "maximize")
                                    {
                                        CaptureNormalBoundsIfNormal();
                                        _wasMaximized = true;
                                        Native.ShowWindow(this.Handle, Native.SW_MAXIMIZE);
                                    }
                                    else if (rmode == "minimize")
                                    {
                                        CaptureNormalBoundsIfNormal();
                                        _wasMinimized = true;
                                        Native.ShowWindow(this.Handle, Native.SW_MINIMIZE);
                                    }
                                    else if (rmode == "restore")
                                    {
                                        Native.ShowWindow(this.Handle, Native.SW_RESTORE);
                                        _wasMaximized = false;
                                        RestoreExactNormalBoundsIfDrifted();
                                    }
                                    if (rw >= 640 && rh >= 480)
                                    {
                                        if (Native.IsZoomed(this.Handle)) Native.ShowWindow(this.Handle, Native.SW_RESTORE);
                                        Native.RECT cur;
                                        Native.GetWindowRect(this.Handle, out cur);
                                        Native.MoveWindow(this.Handle, cur.Left, cur.Top, rw, rh, true);
                                        _normalWindowBounds = new Rectangle(cur.Left, cur.Top, rw, rh);
                                        _hasCapturedNormal = true;
                                        _wasMaximized = false;
                                    }
                                    return BuildProbeInfo();
                                });
                            }
                            else
                            {
                                resp["error_code"] = "UNKNOWN_OP";
                            }
                        }
                        sw.WriteLine(_json.Serialize(resp));
                        sw.Flush();
                        try { pipe.WaitForPipeDrain(); } catch { }
                    }
                    catch { }
                    finally
                    {
                        if (pipe != null) { try { pipe.Dispose(); } catch { } }
                    }
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        private Dictionary<string, object> InvokeOnUi(Func<Dictionary<string, object>> fn)
        {
            Dictionary<string, object> result = new Dictionary<string, object>();
            if (this.IsDisposed || !this.IsHandleCreated)
            {
                result["ok"] = false;
                result["error_code"] = "WINDOW_CLOSED";
                return result;
            }
            if (this.InvokeRequired)
            {
                this.Invoke((MethodInvoker)delegate { result = fn(); });
                return result;
            }
            return fn();
        }

        private void OnFormClosed(object sender, FormClosedEventArgs e)
        {
            if (_pipeCts != null) { try { _pipeCts.Cancel(); } catch { } }
            if (_bigIcon != IntPtr.Zero) { Native.DestroyIcon(_bigIcon); _bigIcon = IntPtr.Zero; }
            if (_smallIcon != IntPtr.Zero) { Native.DestroyIcon(_smallIcon); _smallIcon = IntPtr.Zero; }
        }
    }

    static class Program
    {
        private static HostConfig ParseArgs(string[] args)
        {
            HostConfig cfg = new HostConfig();
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--activate-only") { cfg.ActivateOnly = true; continue; }
                if (a == "--probe") { cfg.ProbeOnly = true; continue; }
                if (a == "--devtools") { cfg.DevTools = true; continue; }
                if (i + 1 >= args.Length) continue;
                string v = args[++i];
                if (a == "--url") cfg.Url = v;
                else if (a == "--instance") cfg.InstanceId = v;
                else if (a == "--window") cfg.WindowSessionId = v;
                else if (a == "--profile") cfg.Profile = v;
                else if (a == "--user-data-dir") cfg.UserDataDir = v;
                else if (a == "--icon") cfg.IconPath = v;
                else if (a == "--title") cfg.Title = v;
                else if (a == "--port") int.TryParse(v, out cfg.Port);
                else if (a == "--width") int.TryParse(v, out cfg.Width);
                else if (a == "--height") int.TryParse(v, out cfg.Height);
                else if (a == "--build-sha") cfg.BuildSha = v;
            }
            return cfg;
        }

        private static string SendPipeCommand(HostConfig cfg, Dictionary<string, object> payload, int timeoutMs)
        {
            JavaScriptSerializer js = new JavaScriptSerializer();
            payload["instance_id"] = cfg.InstanceId;
            payload["window_session_id"] = cfg.WindowSessionId;
            using (NamedPipeClientStream client = new NamedPipeClientStream(".", cfg.PipeName, PipeDirection.InOut))
            {
                client.Connect(timeoutMs);
                StreamWriter sw = new StreamWriter(client, new UTF8Encoding(false), 4096, true);
                StreamReader sr = new StreamReader(client, Encoding.UTF8, false, 4096, true);
                sw.WriteLine(js.Serialize(payload));
                sw.Flush();
                return sr.ReadLine();
            }
        }

        [STAThread]
        static int Main(string[] args)
        {
            HostConfig cfg = ParseArgs(args);
            try { Native.SetCurrentProcessExplicitAppUserModelID(cfg.AumId); } catch { }
            try { Native.SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { } // PER_MONITOR_AWARE_V2

            if (string.IsNullOrEmpty(cfg.InstanceId) || string.IsNullOrEmpty(cfg.WindowSessionId))
            {
                Console.Error.WriteLine("{\"ok\":false,\"error_code\":\"MISSING_BINDING\"}");
                return 2;
            }

            if (cfg.ProbeOnly)
            {
                try
                {
                    string reply = SendPipeCommand(cfg, new Dictionary<string, object> { { "op", "probe" } }, 1200);
                    Console.WriteLine(reply);
                    return 0;
                }
                catch
                {
                    Console.WriteLine("{\"ok\":false,\"error_code\":\"HOST_NOT_RUNNING\"}");
                    return 3;
                }
            }

            if (cfg.ActivateOnly)
            {
                try
                {
                    Dictionary<string, object> cmd = new Dictionary<string, object> { { "op", "activate" }, { "url", cfg.Url } };
                    string reply = SendPipeCommand(cfg, cmd, 1500);
                    Console.WriteLine(reply);
                    return 0;
                }
                catch
                {
                    Console.WriteLine("{\"ok\":false,\"error_code\":\"HOST_NOT_RUNNING\"}");
                    return 3;
                }
            }

            if (cfg.Port < 1024 || cfg.Port > 65535 || string.IsNullOrEmpty(cfg.Url))
            {
                Console.Error.WriteLine("{\"ok\":false,\"error_code\":\"INVALID_TARGET\"}");
                return 2;
            }

            // Single-instance per (instance_id, window_session_id): activate existing window instead of spawning duplicates.
            bool createdNew = false;
            string mutexName = "Local\\Argoism.Host." + cfg.InstanceId + "." + cfg.WindowSessionId;
            using (Mutex mx = new Mutex(true, mutexName, out createdNew))
            {
                if (!createdNew)
                {
                    try
                    {
                        Dictionary<string, object> cmd = new Dictionary<string, object> { { "op", "activate" }, { "url", cfg.Url } };
                        string reply = SendPipeCommand(cfg, cmd, 2000);
                        Console.WriteLine(reply);
                        return 0;
                    }
                    catch
                    {
                        return 3;
                    }
                }

                if (string.IsNullOrEmpty(cfg.IconPath))
                {
                    string localIco = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "argoism.ico");
                    if (File.Exists(localIco)) cfg.IconPath = localIco;
                }

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new ArgoForm(cfg));
                return Environment.ExitCode;
            }
        }
    }
}
