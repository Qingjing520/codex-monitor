// Codex Monitor desktop shell. Only the parent process can send commands over stdin.
using System;
using System.IO;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

static class Program {
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string id);
    [STAThread] static void Main(string[] args) {
        int port;
        if (args.Length != 1 || !Int32.TryParse(args[0], out port) || port<1024 || port>65535) return;
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) {}
        SetCurrentProcessExplicitAppUserModelID("CodexMonitor.Local.Desktop");
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var host = new Shell(port)) {
            host.Start();
            Application.Run();
        }
    }
}

// Keep native ToolStrip input, accessibility and menus. Match the dashboard palette.
sealed class DashboardBar : ToolStripSystemRenderer {
    readonly Mini mini;
    public bool Dark, Compact, CountsOnly;
    public float Scale=1;
    public DashboardBar(Mini source){mini=source;}
    public int Px(int n){return (int)Math.Round(n*Scale);}
    Color Tone(int day,int night){return Color.FromArgb((Dark?night:day)|unchecked((int)0xff000000));}
    public Color Surface {get{return Tone(0xf7f9fc,0x202126);}}
    public Color TextColor {get{return Tone(0x4d5d77,0xc0c6d1);}}
    Color Divider {get{return Tone(0xdce3ee,0x343740);}}
    const TextFormatFlags Flags=TextFormatFlags.NoPadding|TextFormatFlags.SingleLine|
        TextFormatFlags.VerticalCenter|TextFormatFlags.NoPrefix|TextFormatFlags.EndEllipsis;
    public int Measure(Graphics g,string text,Font font){
        return TextRenderer.MeasureText(g,text,font,new Size(32767,32767),Flags & ~TextFormatFlags.EndEllipsis).Width;
    }
    static void Round(Graphics g,Color color,int x,int y,int w,int h,int r){
        int d=Math.Min(Math.Min(w,h),2*r);
        if(d<1)return;
        using(var path=new GraphicsPath())
        using(var brush=new SolidBrush(color)){
            path.AddArc(x,y,d,d,180,90);path.AddArc(x+w-d,y,d,d,270,90);
            path.AddArc(x+w-d,y+h-d,d,d,0,90);path.AddArc(x,y+h-d,d,d,90,90);
            path.CloseFigure();g.FillPath(brush,path);
        }
    }
    void Icon(Graphics g,string name,int x,int cy,Color ink){
        var save=g.Save();
        g.TranslateTransform(x,cy-8*Scale);
        g.ScaleTransform(Scale,Scale);
        using(var p=new Pen(ink,1.45f)){
            p.StartCap=p.EndCap=LineCap.Round;p.LineJoin=LineJoin.Round;
            switch(name){
            case "mini":
                p.Width=1.4f;
                g.DrawLines(p,new[]{new Point(6,13),new Point(2,13),new Point(2,3),new Point(14,3),new Point(14,6)});
                g.DrawRectangle(p,8,8,6,5);break;
            case "pin":
                g.DrawLines(p,new[]{new Point(9,2),new Point(14,7),new Point(12,7),new Point(9,10),
                    new Point(9,13),new Point(3,7),new Point(6,7),new Point(9,4),new Point(9,2)});
                g.DrawLine(p,6,10,2,14);break;
            case "key":
                g.DrawRectangle(p,1,3,14,10);
                for(int i=4;i<=12;i+=4){g.DrawLine(p,i,6,i+.1f,6);g.DrawLine(p,i,8,i+.1f,8);}
                g.DrawLine(p,5,10.5f,11,10.5f);break;
            case "startup":
                g.DrawRectangle(p,2,2,12,12);g.DrawLine(p,8,2,8,14);g.DrawLine(p,2,8,14,8);break;
            case "hide":
                g.DrawLines(p,new[]{new Point(6,2),new Point(2,2),new Point(2,14),new Point(14,14),new Point(14,10)});
                g.DrawLines(p,new[]{new Point(8,4),new Point(8,8),new Point(12,8)});g.DrawLine(p,8,8,14,2);break;
            case "reload":
                g.DrawArc(p,2,2,12,12,195,300);
                g.DrawLines(p,new[]{new Point(2,2),new Point(2,6),new Point(6,6)});break;
            case "web":
                g.DrawEllipse(p,1.5f,1.5f,13,13);g.DrawEllipse(p,5,1.5f,6,13);g.DrawLine(p,2,8,14,8);break;
            case "exit":
                g.DrawArc(p,2,2,12,12,-55,290);g.DrawLine(p,8,1,8,8);break;
            case "check":
                g.DrawLines(p,new[]{new Point(2,8),new Point(6,12),new Point(14,4)});break;
            case "snap":
                g.DrawLine(p,2,2,2,14);g.DrawRectangle(p,5,3,9,10);break;
            case "opacity":
                g.DrawEllipse(p,2,2,12,12);
                using(var b=new SolidBrush(ink))g.FillPie(b,2,2,12,12,90,180);break;
            case "window":
                g.DrawRectangle(p,1.5f,2.5f,13,11);g.DrawLine(p,2,6,14,6);break;
            case "options":
                g.DrawLine(p,2,5,4,5);g.DrawEllipse(p,4,3,4,4);g.DrawLine(p,8,5,14,5);
                g.DrawLine(p,2,11,8,11);g.DrawEllipse(p,8,9,4,4);g.DrawLine(p,12,11,14,11);break;
            case "right":
                g.DrawLines(p,new[]{new Point(6,4),new Point(10,8),new Point(6,12)});break;
            case "down":
                g.DrawLines(p,new[]{new Point(4,6),new Point(8,10),new Point(12,6)});break;
            case "activity":
                g.DrawLines(p,new[]{new Point(1,8),new Point(4,8),new Point(6,2),new Point(10,14),new Point(12,8),new Point(15,8)});break;
            case "alerts":
                g.DrawArc(p,4,2,8,8,180,180);
                g.DrawLines(p,new[]{new Point(4,6),new Point(4,8),new Point(2,11),new Point(14,11),new Point(12,8),new Point(12,6)});
                g.DrawArc(p,6,10,4,4,30,120);break;
            }
        }
        g.Restore(save);
    }
    void Summary(Graphics g,ToolStripItem item){
        var font=item.Font;
        int cy=item.Height/2, h=Px(22);
        Color ink=Tone(0x087658,0x61ddb2), fill=Tone(0xdcf7ec,0x15392f);
        switch(mini.State){
        case "wait":case "retry":case "unknown":ink=Tone(0xa44e07,0xffbb72);fill=Tone(0xfff1da,0x432f1c);break;
        case "fail":ink=Tone(0xb3263a,0xff8c98);fill=Tone(0xffebed,0x45232c);break;
        case "power":ink=Tone(0x7542ca,0xc0a4ff);fill=Tone(0xf3edff,0x342850);break;
        }
        int offset=CountsOnly?Px(9):Px(18);
        int w=Measure(g,mini.Status(),font)+Px(31);
        int counters=Px(42)+Measure(g,mini.ActiveCount,font)+Measure(g,mini.AlertCount,font)+2*offset;
        bool dotOnly=CountsOnly&&w+counters>item.Width;
        if(dotOnly)w=Px(10);
        else{
            Round(g,fill,0,cy-h/2,w,h,h/2);
            TextRenderer.DrawText(g,mini.Status(),font,new Rectangle(Px(20),0,w-Px(21),item.Height),ink,Flags);
        }
        using(var brush=new SolidBrush(ink))g.FillEllipse(brush,dotOnly?Px(1):Px(9),cy-Px(3),Px(6),Px(6));
        int x=w+offset;
        for(int i=0;i<2;i++){
            string number=i==0?mini.ActiveCount:mini.AlertCount;
            string label=i==0?mini.ActiveLabel:mini.AlertLabel;
            Color color=number=="0"||number=="-"?TextColor:
                i==0?Tone(0x087658,0x61ddb2):Tone(0xa44e07,0xffbb72);
            Icon(g,i==0?"activity":"alerts",x,cy,color);
            x+=Px(21);
            if(!CountsOnly){
                int width=Measure(g,label,font);
                TextRenderer.DrawText(g,label,font,new Rectangle(x,0,width+2,item.Height),TextColor,Flags);
                x+=width+Px(7);
            }
            int n=Measure(g,number,font);
            TextRenderer.DrawText(g,number,font,new Rectangle(x,0,n+2,item.Height),color,Flags);
            x+=n+offset;
        }
    }
    Color MenuSurface {get{return Tone(0xffffff,0x191a1e);}}
    protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e){
        e.Graphics.Clear(e.ToolStrip is ToolStripDropDown?MenuSurface:Surface);
    }
    protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e){
        int y=e.Item.Height/2;
        using(var p=new Pen(Divider))e.Graphics.DrawLine(p,Px(10),y,e.Item.Width-Px(10),y);
    }
    protected override void OnRenderItemCheck(ToolStripItemImageRenderEventArgs e){}
    protected override void OnRenderArrow(ToolStripArrowRenderEventArgs e){
        if(e.Item is ToolStripMenuItem)return;
        e.ArrowColor=TextColor;base.OnRenderArrow(e);
    }
    protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e){
        var item=(ToolStripMenuItem)e.Item;
        int rowWidth=Math.Min(item.Width,e.ToolStrip.ClientSize.Width-item.Bounds.Left-1);
        var g=e.Graphics;
        var save=g.Save();
        g.SmoothingMode=SmoothingMode.AntiAlias;
        bool over=item.Selected||item.Pressed, danger=item.Name=="exit";
        Color accent=Tone(0x244db7,0xa6c2ff);
        Color ink=danger?Tone(0xb3263a,0xff8c98):item.Checked||over?accent:Tone(0x18223a,0xf0f2f6);
        int cy=item.Height/2;
        if(over||item.Checked)Round(g,danger?Tone(0xffebed,0x45232c):
            item.Checked?Tone(0xe7eeff,0x233454):Tone(0xf1f5ff,0x282e3e),
            Px(4),1,rowWidth-Px(8),item.Height-2,Px(7));
        int left=Px(item.Name.Length==0?14:39),right=rowWidth-Px(33);
        Icon(g,item.Name,Px(13),cy,over||danger||item.Checked?ink:TextColor);
        if(item.HasDropDownItems)Icon(g,"right",rowWidth-Px(26),cy,TextColor);
        else if(item.Checked)Icon(g,"check",rowWidth-Px(26),cy,accent);
        if(!String.IsNullOrEmpty(item.ShortcutKeyDisplayString)){
            var hint=item.ShortcutKeyDisplayString;
            int width=Measure(g,hint,item.Font)+2;
            TextRenderer.DrawText(g,hint,item.Font,new Rectangle(right-width,0,width,item.Height),TextColor,Flags);
            right-=width+Px(10);
        }
        TextRenderer.DrawText(g,item.Text,item.Font,new Rectangle(left,0,Math.Max(1,right-left),item.Height),ink,Flags);
        g.Restore(save);
    }
    protected override void OnRenderButtonBackground(ToolStripItemRenderEventArgs e){}
    protected override void OnRenderDropDownButtonBackground(ToolStripItemRenderEventArgs e){}
    protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e){
        if(e.ToolStrip is ToolStripDropDown){
            using(var p=new Pen(Divider))e.Graphics.DrawRectangle(p,0,0,e.ToolStrip.Width-1,e.ToolStrip.Height-1);
            return;
        }
        int y=e.ToolStrip.Height-1;
        using(var p=new Pen(Divider))e.Graphics.DrawLine(p,0,y,e.ToolStrip.Width,y);
    }
    protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e){
        if(e.Item is ToolStripMenuItem)return; // Labels and shortcut keys are painted together.
        var item=e.Item;
        var g=e.Graphics;
        var save=g.Save();
        g.SmoothingMode=SmoothingMode.AntiAlias;
        if(item is ToolStripLabel)Summary(g,item);
        else{
            var b=item as ToolStripButton;
            bool on=b!=null && b.Checked, over=item.Selected||item.Pressed;
            var ink=on||over?Tone(0x244db7,0xa6c2ff):TextColor;
            if(on||over)Round(g,on?(over?Tone(0xd6e4ff,0x324b71):Tone(0xe4edff,0x233454)):
                Tone(0xebeef6,0x303540),0,0,item.Width-1,item.Height-1,Px(7));
            int cy=item.Height/2;
            Icon(g,item.Name,Compact?(item.Width-Px(16))/2:Px(9),cy,ink);
            if(!Compact){
                TextRenderer.DrawText(g,item.Text,item.Font,new Rectangle(Px(31),0,item.Width-Px(31),item.Height),ink,Flags);
                if(item.Name=="options")Icon(g,"down",item.Width-Px(21),cy,ink);
            }
        }
        g.Restore(save);
    }
}

class Shell : Form {
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
    readonly DashboardBar bar;
    bool dark, panelLocked;
    public void StyleMenu(ToolStripDropDown menu,params string[] icons){
        var list=(ToolStripDropDownMenu)menu;
        list.Renderer=bar;
        list.ShowImageMargin=list.ShowCheckMargin=false;
        list.Font=Font;
        for(int i=0;i<list.Items.Count;i++){
            var item=list.Items[i];
            if(item is ToolStripSeparator)continue;
            item.Name=i<icons.Length?icons[i]:"";
        }
        list.Opening+=(s,e)=>{
            int width=0;
            using(var g=list.CreateGraphics()){
                foreach(ToolStripItem row in list.Items){
                    var mi=row as ToolStripMenuItem;
                    if(mi==null)continue;
                    mi.Padding=new Padding(bar.Px(mi.Name.Length>0?39:14),bar.Px(8),bar.Px(33),bar.Px(8));
                    int required=bar.Measure(g,mi.Text,mi.Font)+bar.Px(mi.Name.Length>0?85:60);
                    if(!String.IsNullOrEmpty(mi.ShortcutKeyDisplayString))
                        required+=bar.Measure(g,mi.ShortcutKeyDisplayString,mi.Font)+bar.Px(11);
                    width=Math.Max(width,required);
                }
            }
            list.MinimumSize=new Size(width,0);
        };
        list.Opened+=(s,e)=>{
            int rounded=2;
            DwmSetWindowAttribute(list.Handle,33,ref rounded,4);
        };
    }
    void LayoutBar(){
        strip.SuspendLayout();
        int width=strip.ClientSize.Width, h=bar.Px(27);
        int right=SystemInformation.VerticalScrollBarWidth;
        int edge=Math.Max(bar.Px(10),Math.Max((width-right-bar.Px(1400))/2,(int)((width-right)*.03)));
        int available=width-2*edge-right;
        int gap=bar.Px(4);
        int summary, miniWidth, pinWidth, menuWidth;
        using(var g=strip.CreateGraphics()){
            summary=bar.Measure(g,status.Text,strip.Font)+bar.Px(120);
            miniWidth=bar.Measure(g,floatButton.Text,strip.Font)+bar.Px(41);
            pinWidth=bar.Measure(g,pin.Text,strip.Font)+bar.Px(41);
            menuWidth=bar.Measure(g,settings.Text,strip.Font)+bar.Px(58);
        }
        int actions=miniWidth+pinWidth+menuWidth+3*gap;
        bar.Compact=available<summary+actions;
        settings.ToolTipText=bar.Compact?settings.Text:"";
        bar.CountsOnly=bar.Compact&&available<summary+bar.Px(118);
        strip.Height=bar.Px(37);
        strip.Padding=new Padding(edge,0,edge+right,0);
        foreach(ToolStripItem item in strip.Items){
            item.Margin=new Padding(item==status?0:gap,(strip.Height-h)/2,0,0);
            if(item==status)continue;
            int w=bar.Compact?bar.Px(32):item==settings?menuWidth:item==pin?pinWidth:miniWidth;
            item.Size=new Size(w,h);
            available-=w+gap;
        }
        status.Size=new Size(Math.Max(1,Math.Min(summary,available-2)),h);
        strip.ResumeLayout(true);
        strip.Invalidate();
    }
    void Theme(bool night){
        if(dark==night)return;
        dark=night;
        int enabled=night?1:0;
        DwmSetWindowAttribute(Handle,20,ref enabled,4);
        bar.Dark=night;
        strip.BackColor=bar.Surface;
        strip.ForeColor=bar.TextColor;
        strip.Invalidate();
    }

    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr h, int id, uint mods, uint key);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr h, int id);
    readonly StreamWriter pipe = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush=true };
    readonly string origin, folder, config;
    readonly Mini mini;
    Notice notice;
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval=1000 };
    readonly ToolStrip strip = new ToolStrip();
    readonly ToolStripButton floatButton = new ToolStripButton(), pin = new ToolStripButton();
    readonly ToolStripDropDownButton settings = new ToolStripDropDownButton();
    readonly ToolStripMenuItem hotkey = new ToolStripMenuItem(), startup = new ToolStripMenuItem();
    readonly ToolStripMenuItem browser = new ToolStripMenuItem(), reload = new ToolStripMenuItem();
    readonly ToolStripMenuItem silent = new ToolStripMenuItem(), exit = new ToolStripMenuItem();
    readonly ToolStripLabel status = new ToolStripLabel();
    readonly Label message = new Label { Dock=DockStyle.Fill,TextAlign=ContentAlignment.MiddleCenter };
    WebView2 web;
    bool en, closing, inTray=true, registered, wantsKey, initialized, sleeping;
    bool shownMini, startHidden, loader, suspended, reloadOnRestore;
    DateTime inactive, opening;
    Rectangle normal;
    public string L(string zh,string english){return en?english:zh;}
    public void Send(string s) { try { pipe.WriteLine(s); } catch (IOException) { Shutdown(); } }
    public Shell(int port) {
        origin="http://127.0.0.1:"+port;
        folder=Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA") ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),".codex-monitor");
        Directory.CreateDirectory(folder);
        config=Path.Combine(folder,"window-"+port+".ini");
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Text="Codex Monitor";
        Font=new Font("Microsoft YaHei UI",9);
        StartPosition=FormStartPosition.Manual;
        MinimumSize=new Size(520,420);
        var screen=Screen.PrimaryScreen.WorkingArea;
        Size=new Size(Math.Min(1730,screen.Width-60),Math.Min(1180,screen.Height-60));
        Location=new Point(screen.Left+(screen.Width-Width)/2,screen.Top+(screen.Height-Height)/2);
        mini=new Mini(this);
        strip.GripStyle=ToolStripGripStyle.Hidden;
        bar=new DashboardBar(mini);
        using(var g=Graphics.FromHwnd(IntPtr.Zero))bar.Scale=g.DpiX/96f;
        strip.Renderer=bar;
        strip.BackColor=bar.Surface;
        strip.ForeColor=bar.TextColor;
        strip.AutoSize=false;
        strip.CanOverflow=false;
        settings.ShowDropDownArrow=false;
        floatButton.Name="mini";pin.Name="pin";settings.Name="options";
        strip.Font=Font;
        strip.Items.AddRange(new ToolStripItem[]{status,settings,pin,floatButton});
        settings.Alignment=pin.Alignment=floatButton.Alignment=ToolStripItemAlignment.Right;
        settings.DropDownItems.AddRange(new ToolStripItem[]{hotkey,startup,silent,new ToolStripSeparator(),reload,browser,new ToolStripSeparator(),exit});
        hotkey.ShortcutKeyDisplayString="Ctrl + Alt + M";
        StyleMenu(settings.DropDown,"key","startup","hide","","reload","web","","exit");
        settings.AutoToolTip=false;
        settings.DropDownOpening+=(s,e)=>strip.ShowItemToolTips=false;
        settings.DropDownClosed+=(s,e)=>strip.ShowItemToolTips=true;
        foreach(ToolStripItem item in strip.Items){
            item.AutoSize=false;
            item.DisplayStyle=ToolStripItemDisplayStyle.Text;
            item.Overflow=ToolStripItemOverflow.Never;
        }
        floatButton.Click+=(s,e)=>ToggleMini();
        pin.Click+=(s,e)=>{pin.Checked=TopMost=!TopMost;Save();};
        hotkey.Click+=(s,e)=>SetHotkey(!registered);
        startup.Click+=(s,e)=>Send(startup.Checked?"startup-off":"startup-on");
        silent.Click+=(s,e)=>{silent.Checked=startHidden=!startHidden; Save(); Send(startHidden?"hidden-on":"hidden-off");};
        browser.Click+=(s,e)=>Send("browser");
        reload.Click+=(s,e)=>{ReleaseWeb();Open();};
        exit.Click+=(s,e)=>{
            if (MessageBox.Show(this,L("退出监控服务将取消当前自动关机计划。确认退出？","Exiting cancels any shutdown plan. Exit Monitor?"),"Codex Monitor",
                MessageBoxButtons.OKCancel,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)==DialogResult.OK)Send("exit");
        };
        Controls.Add(message); Controls.Add(strip);
        Restore();
        normal=Bounds;
        Language(false);
        strip.ClientSizeChanged+=(s,e)=>LayoutBar();
        timer.Tick+=(s,e)=>TickShell();
        Resize+=(s,e)=>CheckVisibility();
        VisibleChanged+=(s,e)=>CheckVisibility();
        ResizeEnd+=(s,e)=>Save();
        LocationChanged+=(s,e)=>{if(WindowState==FormWindowState.Normal&&Visible)normal=Bounds;};
    }
    void Language(bool value) {
        en=value;
        floatButton.Text=L("悬浮窗","Mini");
        pin.Text=L("置顶","Pin");
        settings.Text=L("桌面选项","Desktop");
        hotkey.Text=L("全局唤醒","Global shortcut");
        startup.Text=L("登录 Windows 时启动","Start at sign-in");
        silent.Text=L("启动时隐藏主窗口","Start in tray");
        browser.Text=L("在浏览器中打开","Open in browser");
        reload.Text=L("重新加载面板","Reload dashboard");
        exit.Text=L("退出监控服务","Quit Monitor");
        message.Text=L("正在打开本机面板…","Opening local dashboard…");
        floatButton.ToolTipText=L("显示或隐藏悬浮窗","Show or hide mini window");
        pin.ToolTipText=L("主窗口置顶","Keep dashboard on top");
        status.Text=status.ToolTipText=mini.StatusText;
        LayoutBar();
        mini.Invalidate();
    }
    public static Rectangle Fit(Rectangle rect) {
        Rectangle area=Screen.FromRectangle(rect).WorkingArea;
        int w=Math.Min(area.Width,rect.Width),h=Math.Min(area.Height,rect.Height);
        return new Rectangle(Math.Max(area.Left,Math.Min(area.Right-w,rect.X)),
            Math.Max(area.Top,Math.Min(area.Bottom-h,rect.Y)),w,h);
    }
    void Restore() {
        try {
            var a=Array.ConvertAll(File.ReadAllText(config).Trim().Split(' '),Int32.Parse);
            if((a.Length!=13&&a.Length!=14&&(a.Length!=15||a[14]!=2))||a[2]<520||a[3]<420)return;
            Bounds=Fit(new Rectangle(a[0],a[1],a[2],a[3]));
            mini.Snap=a[8]==1;
            // The old auto-collapse strip floated even with the pin unchecked.
            bool oldStrip=a.Length==14&&a[6]==0&&a[13]==1;
            mini.TopMost=oldStrip||a[6]==1;
            mini.RestoreLayout(new Point(a[4],a[5]),oldStrip||(a.Length==15&&a[13]==1));
            mini.Opacity=Math.Max(0.55,Math.Min(1,a[7]/100.0));
            pin.Checked=TopMost=a[9]==1;
            wantsKey=a[10]==1;
            shownMini=a[11]==1;
            silent.Checked=startHidden=a[12]==1;
        } catch(Exception) {}
    }
    public void Save() {
        if(!initialized||closing)return;
        if(WindowState==FormWindowState.Normal&&Visible)normal=Bounds;
        try {
            File.WriteAllText(config,string.Join(" ",new int[]{normal.X,normal.Y,normal.Width,normal.Height,
                mini.Left,mini.Top,mini.TopMost?1:0,(int)Math.Round(mini.Opacity*100),mini.Snap?1:0,
                TopMost?1:0,wantsKey?1:0,mini.Visible?1:0,startHidden?1:0,mini.Folded?1:0,2}));
        } catch(IOException){} catch(UnauthorizedAccessException){}
    }
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window,uint flags);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    IntPtr returnWindow;
    void HideDashboard(){
        if(web!=null)web.Visible=false;
        Hide();
        BeginInvoke(new Action(TickShell));
    }
    void ToggleDashboard(){
        if(closing||!Enabled)return;
        var front=GetForegroundWindow();
        if(!Background&&GetAncestor(front,2)==Handle){
            var previous=returnWindow;
            returnWindow=IntPtr.Zero;
            if(previous!=IntPtr.Zero&&IsWindowVisible(previous)&&!IsIconic(previous))
                SetForegroundWindow(previous);
            if(inTray)HideDashboard();
            else WindowState=FormWindowState.Minimized;
            return;
        }
        Open();
        if(front!=Handle)returnWindow=front;
    }
    void SetHotkey(bool on) {
        if(registered)UnregisterHotKey(Handle,71);
        registered=on&&RegisterHotKey(Handle,71,0x4003,77);
        hotkey.Checked=wantsKey=registered;
        if(on&&!registered)Send("key-failed");
        Save();
    }
    protected override void WndProc(ref Message m) {
        // Intercept WM_CLOSE before WinForms tears down the controller handle.
        if(m.Msg==0x10&&!closing){
            if(inTray)HideDashboard();
            else exit.PerformClick();
            return;
        }
        if(m.Msg==0x312&&m.WParam.ToInt32()==71){ToggleDashboard();return;}
        base.WndProc(ref m);
        if(m.Msg==0x02e0&&bar!=null){
            bar.Scale=(m.WParam.ToInt32()&0xffff)/96f;
            LayoutBar();
        }
    }
    public void Start() {
        var handle=Handle;
        initialized=true;
        if(wantsKey)SetHotkey(true);
        if(shownMini)ToggleMini();
        ReportMiniPin();
        timer.Start();
        var thread=new Thread(delegate(){
            try {
                using(var input=new StreamReader(Console.OpenStandardInput(),Encoding.UTF8)){
                    string line;
                    while((line=input.ReadLine())!=null){
                        var item=line;
                        BeginInvoke(new Action(()=>Command(item)));
                        if(item=="quit")return;
                    }
                }
            }catch(Exception){}
            try{BeginInvoke(new Action(Shutdown));}catch(InvalidOperationException){}
        });
        thread.IsBackground=true;thread.Start();
        Send("ready");
    }
    void Shutdown(){
        if(closing)return;
        Save();closing=true;timer.Stop();
        if(registered)UnregisterHotKey(Handle,71);
        timer.Dispose();mini.Dispose();
        if(notice!=null)notice.Dispose();
        ReleaseWeb();
        Dispose();Application.ExitThread();
    }
    void ReportMiniPin(){
        Send(mini.TopMost?"mini-pin-on":"mini-pin-off");
    }
    public void ToggleMiniPin(){
        mini.TopMost=!mini.TopMost;
        Save();
        ReportMiniPin();
    }
    public void ToggleMini(){
        if(mini.Visible)mini.Hide();
        else {mini.Place(mini.Bounds,false);mini.Show();}
        floatButton.Checked=mini.Visible;
        Send(mini.Visible?"mini-on":"mini-off");
        Save();
    }
    void Command(string line) {
        if(closing)return;
        var args=line.Split(' ');
        switch(args[0]){
        case "open": Open();break;
        case "mini": ToggleMini();break;
        case "mini-pin": ToggleMiniPin();break;
        case "show-mini": if(!mini.Visible)ToggleMini();break;
        case "quit": Shutdown();break;
        case "config":
            Language(args[1]=="en");inTray=args[2]=="1";startup.Checked=args[3]=="1";
            break;
        case "ticket":
            if(web!=null&&web.CoreWebView2!=null&&args[1].Length==43)
                web.CoreWebView2.Navigate(origin+(en?"/en/":"/")+"#login="+args[1]);
            break;
        case "notice":
            if(args.Length!=3)return;
            string detail;
            try{detail=Encoding.UTF8.GetString(Convert.FromBase64String(args[2]));}
            catch(FormatException){return;}
            if(notice!=null)notice.Dispose();
            notice=new Notice(this,args[1],detail);
            notice.Show();
            break;
        case "stats":
            mini.UpdateData(args);
            if(status.Text!=mini.StatusText){
                status.Text=status.ToolTipText=mini.StatusText;
                LayoutBar();
            }
            break;
        }
    }
    public void Open() {
        returnWindow=IntPtr.Zero;
        if(closing)return;
        // A locked document has discarded its session. Reauthorize only on
        // explicit activation, never in the background or on a timer.
        if(panelLocked)ReleaseWeb();
        if(WindowState==FormWindowState.Minimized)WindowState=FormWindowState.Normal;
        if(!Visible){if(WindowState==FormWindowState.Normal)Bounds=Fit(Bounds);Show();}
        Activate();
        if(web!=null&&web.CoreWebView2==null&&opening==DateTime.MinValue)ReleaseWeb();
        if(web==null)CreateWeb();else CheckVisibility();
    }
    bool Background {get{return !Visible||WindowState==FormWindowState.Minimized;}}
    void CheckVisibility(){
        if(!initialized||closing)return;
        if(Background){
            if(inactive==DateTime.MinValue)inactive=DateTime.UtcNow;
            if(web!=null)web.Visible=false;
        }else{
            inactive=DateTime.MinValue;
            if(web==null && reloadOnRestore){CreateWeb();return;}
            if(web!=null && web.CoreWebView2!=null){
                web.Visible=true;
                try{web.CoreWebView2.Resume();}catch(InvalidOperationException){}
                if(sleeping)Send("resumed");
                sleeping=suspended=false;
            }
        }
    }
    async void TickShell() {
        if(web==null||closing)return;
        if(opening!=DateTime.MinValue && DateTime.UtcNow-opening>TimeSpan.FromSeconds(30)){
            Unavailable();return;
        }
        if(!Background)return;
        if(inactive==DateTime.MinValue)inactive=DateTime.UtcNow;
        double seconds=(DateTime.UtcNow-inactive).TotalSeconds;
        if(opening==DateTime.MinValue && web.CoreWebView2==null){
            ReleaseInactive();return;
        }
        if(seconds>=300 || (seconds>=12 && sleeping && !suspended)){ReleaseInactive();return;}
        if(sleeping||web.CoreWebView2==null||opening!=DateTime.MinValue)return;
        sleeping=true;
        var current=web;
        try{
            current.Visible=false;
            bool ok=await current.CoreWebView2.TrySuspendAsync();
            if(current!=web)return;
            if(!Background)CheckVisibility();
            else if(ok){suspended=true;Send("suspended");}
            else {ReleaseInactive();}
        }catch(Exception){
            if(current==web&&Background){ReleaseInactive();}
        }
    }
    void ReleaseInactive(){
        reloadOnRestore=true;
        ReleaseWeb();
        Send("released");
    }
    void ReleaseWeb(){
        var old=web;web=null;panelLocked=false;sleeping=suspended=false;opening=DateTime.MinValue;
        if(old!=null){Controls.Remove(old);old.Dispose();}
    }
    void Unavailable(){
        var prompt=!Background;
        ReleaseWeb();Hide();
        if(prompt)Send("fallback");
    }
    async void CreateWeb() {
        reloadOnRestore=false;
        opening=DateTime.UtcNow;
        var current=new WebView2 { Dock=DockStyle.Fill };
        web=current;
        Controls.Add(current);current.BringToFront();
        try {
            if(!loader){CoreWebView2Environment.SetLoaderDllFolderPath(AppDomain.CurrentDomain.BaseDirectory);loader=true;}
            var env=await CoreWebView2Environment.CreateAsync(null,Path.Combine(folder,"WebView-"+new Uri(origin).Port));
            if(web!=current)return;
            await current.EnsureCoreWebView2Async(env);
            if(web!=current)return;
            var core=current.CoreWebView2;
            var opts=core.Settings;
            opts.AreHostObjectsAllowed=false; opts.IsWebMessageEnabled=true;
            // Local document hints only. A lock hint cannot grant access or launch a window.
            core.WebMessageReceived+=(s,e)=>{
                Uri u;
                if(current!=web||!Uri.TryCreate(e.Source,UriKind.Absolute,out u)||
                    u.GetLeftPart(UriPartial.Authority)!=origin||
                    (u.AbsolutePath!="/"&&u.AbsolutePath!="/en/"))return;
                if(e.WebMessageAsJson=="\"dark\"")Theme(true);
                else if(e.WebMessageAsJson=="\"light\"")Theme(false);
                else if(e.WebMessageAsJson=="\"locked\"")panelLocked=true;
            };
            opts.AreDevToolsEnabled=false;opts.IsStatusBarEnabled=false;
            opts.IsPasswordAutosaveEnabled=false;opts.IsGeneralAutofillEnabled=false;
            core.NavigationStarting+=(s,e)=>{
                Uri u;
                e.Cancel= !Uri.TryCreate(e.Uri,UriKind.Absolute,out u) ||
                    u.GetLeftPart(UriPartial.Authority)!=origin ||
                    (u.AbsolutePath!="/"&&u.AbsolutePath!="/en/");
            };
            core.NewWindowRequested+=(s,e)=>{
                e.Handled=true;
                if(e.IsUserInitiated && (e.Uri==origin+"/LICENSES.txt" ||
                    e.Uri.StartsWith("https://github.com/Qingjing520/codex-monitor/releases/",StringComparison.Ordinal)))
                    try{Process.Start(new ProcessStartInfo(e.Uri){UseShellExecute=true});}catch(Exception){}
            };
            core.NavigationCompleted+=(s,e)=>{
                if(web!=current)return;
                if(e.IsSuccess){opening=DateTime.MinValue;Send("loaded");}
                else if(e.WebErrorStatus!=CoreWebView2WebErrorStatus.OperationCanceled)
                    BeginInvoke(new Action(()=>{if(web==current)Unavailable();}));
            };
            core.ProcessFailed+=(s,e)=>{
                if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited||
                   e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited)
                    BeginInvoke(new Action(()=>{if(web==current){if(Background)ReleaseInactive();else {ReleaseWeb();CreateWeb();}}}));
            };
            await core.AddScriptToExecuteOnDocumentCreatedAsync("if(location.origin==='"+origin+"')window.monitorDesktop=true;");
            if(web==current)Send("login");
        }catch(Exception){if(web==current)Unavailable();}
    }
}

// A non-activating feedback window. Never takes keyboard focus from the user.
class Notice : Form {
    readonly System.Windows.Forms.Timer dismiss=new System.Windows.Forms.Timer();
    readonly Shell host;
    readonly string heading, detail, hint;
    readonly bool test;
    readonly float scale;
    public Notice(Shell owner,string kind,string text){
        host=owner;test=kind!="event";
        Text="Codex Monitor Notice";
        heading=test?host.L("通知测试","Notification test"):"Codex Monitor";
        detail=text;
        hint=test?host.L("点击关闭","Click to dismiss"):host.L("点击打开监控面板","Click to open Monitor");
        FormBorderStyle=FormBorderStyle.None;
        ShowInTaskbar=false;TopMost=true;DoubleBuffered=true;
        StartPosition=FormStartPosition.Manual;
        BackColor=Color.FromArgb(24,30,44);
        Cursor=Cursors.Hand;
        using(var g=Graphics.FromHwnd(IntPtr.Zero))scale=Math.Max(1,g.DpiX/96f);
        var area=Screen.FromPoint(Cursor.Position).WorkingArea;
        int height=test||text.Length>30||text.Contains("\n")?130:100;
        Size=new Size((int)(400*scale),(int)(height*scale));
        Location=new Point(area.Left+(area.Width-Width)/2,area.Top+(int)(18*scale));
        dismiss.Interval=test?8500:6500;
        dismiss.Tick+=(s,e)=>Close();
        Shown+=(s,e)=>dismiss.Start();
    }
    protected override bool ShowWithoutActivation {get{return true;}}
    protected override CreateParams CreateParams {
        get {var p=base.CreateParams;p.ExStyle|=0x08000000|0x80;return p;}
    }
    protected override void Dispose(bool disposing){
        if(disposing)dismiss.Dispose();
        base.Dispose(disposing);
    }
    protected override void OnMouseUp(MouseEventArgs e){
        bool open=!test&&e.Button==MouseButtons.Left&&e.X<Width-44*scale;
        Close();
        if(open)host.Send("open-panel");
    }
    protected override void OnPaint(PaintEventArgs e){
        var g=e.Graphics;
        g.ScaleTransform(scale,scale);
        using(var pen=new Pen(Color.FromArgb(66,83,110)))
        using(var title=new Font("Microsoft YaHei UI",15,FontStyle.Bold,GraphicsUnit.Pixel))
        using(var body=new Font("Microsoft YaHei UI",13,FontStyle.Regular,GraphicsUnit.Pixel))
        using(var small=new Font("Microsoft YaHei UI",12,FontStyle.Regular,GraphicsUnit.Pixel))
        using(var dim=new SolidBrush(Color.FromArgb(160,183,212)))
        using(var accent=new SolidBrush(Color.FromArgb(94,225,187)))
        using(var fmt=new StringFormat {Trimming=StringTrimming.EllipsisCharacter,FormatFlags=StringFormatFlags.LineLimit}){
            int height=(int)Math.Round(Height/scale);
            g.DrawRectangle(pen,0,0,399,height-1);
            using(var bitmap=host.Icon.ToBitmap())g.DrawImage(bitmap,new Rectangle(15,11,24,24));
            g.DrawString(heading,title,Brushes.White,46,14);
            g.DrawString("×",title,dim,369,13);
            g.DrawString(detail,body,Brushes.White,new RectangleF(15,42,370,60),fmt);
            g.DrawString(hint,small,accent,15,height-27);
        }
    }
}

class Mini : Form {
    readonly Shell host;
    readonly System.Windows.Forms.Timer pulse = new System.Windows.Forms.Timer {Interval=250};
    int frame;
    Point grab, start;
    bool dragging, arrowDown, arrowHot;
    Point? stripOrigin;
    public bool Folded {get;private set;}
    public bool Snap=true;
    string state="idle",active="–",attention="–",retry="–",tokens="–",gpu="–",vram="–",power="off";
    Color light=Color.FromArgb(94,225,187);
    public string State {get{return state;}}
    public string ActiveCount {get{return active;}}
    public string AlertCount {get{return attention;}}
    public string ActiveLabel {get{return host.L("进行中","Active");}}
    public string AlertLabel {get{return host.L("需关注","Alerts");}}
    public string StatusText {get{return Status()+"   "+ActiveLabel+" "+active+"  ·  "+AlertLabel+" "+attention;}}
    public string Status(){
        switch(state) {
        case "run": return host.L("工作中","Working");
        case "wait": return host.L("待确认","Waiting");
        case "fail": return host.L("请求失败","Failed");
        case "retry": return host.L("重连中","Retrying");
        case "done": return host.L("已完成","Done");
        case "power": return host.L("待关机","Shutdown");
        case "unknown":return host.L("更新中","Checking");
        default: return host.L("空闲","Idle");
        }
    }
    public Mini(Shell owner){
        host=owner;
        Text="Codex Monitor Mini";
        FormBorderStyle=FormBorderStyle.None;
        ShowInTaskbar=false;TopMost=true;DoubleBuffered=true;
        StartPosition=FormStartPosition.Manual;
        using(var g=Graphics.FromHwnd(IntPtr.Zero))ResizeForDpi(g.DpiX);
        var wa=Screen.PrimaryScreen.WorkingArea;
        Location=new Point(wa.Right-Width-20,wa.Bottom-Height-20);
        BackColor=Color.FromArgb(23,28,42);
        pulse.Tick+=(s,e)=>{frame++;Invalidate(new Rectangle(0,0,ScalePx(72),ScalePx(61)));};
        VisibleChanged+=(s,e)=>pulse.Enabled=Visible;
        FormClosing+=(s,e)=>{if(e.CloseReason==CloseReason.UserClosing){e.Cancel=true;host.ToggleMini();}};
    }
    float scale=1;
    int ScalePx(int v){return (int)Math.Round(v*scale);}
    Size PanelSize {get{return new Size(ScalePx(284),ScalePx(184));}}
    Size StripSize {get{return new Size(ScalePx(176),ScalePx(46));}}
    void ResizeForDpi(float dpi){
        scale=Math.Max(1,dpi/96f);
        Size=Folded?StripSize:PanelSize;
        Shape();
    }
    void Shape(){
        if(!Folded){Region=null;return;}
        using(var path=new GraphicsPath()){
            int d=Height;
            path.AddArc(0,0,d,d,90,180);
            path.AddArc(Width-d,0,d,d,270,180);
            path.CloseFigure();
            Region=new Region(path);
        }
    }
    // Keep the nearest corner anchored and grow toward the usable screen area.
    static Rectangle AtCorner(Rectangle from,Size size){
        var area=Screen.FromRectangle(from).WorkingArea;
        int x=from.Left-area.Left<=area.Right-from.Right?from.Left:from.Right-size.Width;
        int y=from.Top-area.Top<=area.Bottom-from.Bottom?from.Top:from.Bottom-size.Height;
        return Placement(new Rectangle(new Point(x,y),size),area,true,false,0,0,0);
    }
    public void RestoreLayout(Point location,bool small){
        Folded=small;
        Place(new Rectangle(location,small?StripSize:PanelSize),false);
        Shape();
    }
    void ToggleLayout(){
        // Preserve the exact return point if expansion had to shift away from an edge.
        Rectangle target=AtCorner(Bounds,Folded?PanelSize:StripSize);
        if(Folded)stripOrigin=Location;
        else if(stripOrigin.HasValue){
            var previous=new Rectangle(stripOrigin.Value,StripSize);
            if(Screen.FromRectangle(previous).WorkingArea.Contains(previous))target=previous;
        }
        Folded=!Folded;
        Bounds=target;
        Shape();
        SetArrowHot(false);
        Invalidate();
        host.Save();
    }
    Rectangle ArrowBounds {
        get{return Folded?new Rectangle(ScalePx(136),0,ScalePx(36),ScalePx(38)):
            new Rectangle(ScalePx(189),ScalePx(3),ScalePx(33),ScalePx(38));}
    }
    void SetArrowHot(bool hot){
        if(arrowHot==hot)return;
        arrowHot=hot;
        Cursor=hot?Cursors.Hand:Cursors.Default;
        Invalidate(ArrowBounds);
    }
    protected override void OnMouseLeave(EventArgs e){
        base.OnMouseLeave(e);
        SetArrowHot(false);
    }
    protected override void OnMouseCaptureChanged(EventArgs e){
        base.OnMouseCaptureChanged(e);
        if(!Capture){arrowDown=false;dragging=false;}
    }
    protected override void WndProc(ref Message m){
        base.WndProc(ref m);
        if(m.Msg==0x02e0)ResizeForDpi(m.WParam.ToInt32() & 0xffff);
    }
    protected override bool ShowWithoutActivation {get{return true;}}
    protected override void Dispose(bool disposing){if(disposing)pulse.Dispose();base.Dispose(disposing);}
    public void UpdateData(string[] a){
        state=a[1];active=a[2];attention=a[3];retry=a[4];tokens=a[5];gpu=a[6];vram=a[7];power=a[8];
        if(state=="retry"||state=="wait"||state=="unknown"){light=Color.FromArgb(255,197,104);}
        else if(state=="fail"){light=Color.FromArgb(255,129,143);}
        else if(state=="power"){light=Color.FromArgb(189,165,255);}
        else{light=Color.FromArgb(94,225,187);}
        pulse.Interval=(state=="idle"||state=="done")?720:240;
        if(Visible)Invalidate();
    }
    protected override void OnMouseDown(MouseEventArgs e){
        base.OnMouseDown(e);
        if(e.Button==MouseButtons.Right){MenuAt(e.Location);return;}
        if(e.Button!=MouseButtons.Left)return;
        if(ArrowBounds.Contains(e.Location)){arrowDown=true;Capture=true;return;}
        if(!Folded&&e.Y<ScalePx(44)&&e.X>=ScalePx(222)){
            if(e.X>=ScalePx(248))host.ToggleMini();
            else MenuAt(e.Location);
            return;
        }
        if(e.Clicks==2){host.Open();return;}
        grab=Cursor.Position;start=Location;dragging=true;Capture=true;
    }
    protected override void OnMouseMove(MouseEventArgs e){
        base.OnMouseMove(e);
        SetArrowHot(!dragging&&ArrowBounds.Contains(e.Location));
        if(!dragging||e.Button!=MouseButtons.Left)return;
        Point p=Cursor.Position;
        Location=new Point(start.X+p.X-grab.X,start.Y+p.Y-grab.Y);
    }
    protected override void OnMouseUp(MouseEventArgs e){
        base.OnMouseUp(e);
        if(e.Button!=MouseButtons.Left)return;
        if(arrowDown){
            arrowDown=false;Capture=false;
            if(ArrowBounds.Contains(e.Location))ToggleLayout();
            return;
        }
        if(!dragging)return;
        dragging=false;Capture=false;
        if(Location==start)return;
        Place(Bounds,true);
        host.Save();
    }
    public void Place(Rectangle b,bool dropped){
        var area=Screen.FromRectangle(b).WorkingArea;
        Bounds=Placement(b,area,Snap,dropped,ScalePx(22),ScalePx(76),ScalePx(56));
        if(dropped)stripOrigin=null;
    }
    public static Rectangle Placement(Rectangle b,Rectangle area,bool snap,bool dropped,int distance,int gripX,int gripY){
        // Free placement may cross any edge. Leave a draggable area on this display.
        int visibleX=snap?b.Width:Math.Min(b.Width,gripX);
        int visibleY=snap?b.Height:Math.Min(b.Height,gripY);
        b.X=Math.Max(area.Left-b.Width+visibleX,Math.Min(b.X,area.Right-visibleX));
        b.Y=Math.Max(area.Top-b.Height+visibleY,Math.Min(b.Y,area.Bottom-visibleY));
        if(snap&&dropped){
            if(b.Left-area.Left<=distance)b.X=area.Left;
            else if(area.Right-b.Right<=distance)b.X=area.Right-b.Width;
            if(b.Top-area.Top<=distance)b.Y=area.Top;
            else if(area.Bottom-b.Bottom<=distance)b.Y=area.Bottom-b.Height;
        }
        return b;
    }
    void MenuAt(Point p){
        var menu=new ContextMenuStrip();
        menu.Items.Add(host.L("打开主窗口","Open dashboard"),null,(s,e)=>host.Open());
        menu.Items.Add(new ToolStripMenuItem(host.L("悬浮窗置顶","Keep mini window on top"),null,(s,e)=>host.ToggleMiniPin()){Checked=TopMost});
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(new ToolStripMenuItem(host.L("边缘吸附","Snap to edge"),null,(s,e)=>{Snap=!Snap;if(Snap)Place(Bounds,true);host.Save();}){Checked=Snap});
        var opacity=new ToolStripMenuItem(host.L("不透明度","Opacity"));
        foreach(int value in new[]{60,75,90,100}){
            int n=value;
            opacity.DropDownItems.Add(new ToolStripMenuItem(n+"%",null,(s,e)=>{Opacity=n/100.0;host.Save();}){Checked=Math.Abs(100*Opacity-n)<1});
        }
        menu.Items.Add(opacity);
        menu.Items.Add(host.L("隐藏悬浮窗","Hide mini"),null,(s,e)=>host.ToggleMini());
        host.StyleMenu(menu,"window","pin","","snap","opacity","hide");
        host.StyleMenu(opacity.DropDown);
        menu.Closed+=(s,e)=>{
            if(IsHandleCreated)BeginInvoke(new Action(menu.Dispose));
            else menu.Dispose();
        };
        menu.Show(this,p);
    }
    void LabelAt(Graphics g,string s,int x,int y,int size,Color c,bool bold=false){
        using(var font=new Font("Microsoft YaHei UI",size,bold?FontStyle.Bold:FontStyle.Regular,GraphicsUnit.Pixel))
        using(var brush=new SolidBrush(c))
            g.DrawString(s,font,brush,x,y);
    }
    void DrawArrow(Graphics g,int x,int y,Color dim){
        var saved=g.Save();
        g.SmoothingMode=SmoothingMode.AntiAlias;
        if(arrowHot)using(var brush=new SolidBrush(Color.FromArgb(53,67,92)))g.FillEllipse(brush,x-11,y-11,22,22);
        int direction=Folded?1:-1;
        using(var pen=new Pen(arrowHot?Color.White:dim,1.8f)){
            pen.StartCap=pen.EndCap=LineCap.Round;pen.LineJoin=LineJoin.Round;
            g.DrawLines(pen,new[]{new Point(x-5,y-2*direction),new Point(x,y+2*direction),new Point(x+5,y-2*direction)});
        }
        g.Restore(saved);
    }
    void Cat(Graphics g) {
        // Original terminal-cat motif on a 16 x 16 pixel grid.
        int y=9+(state=="run"?frame%2*2:frame%6==0?1:0);
        Action<int,int,int,int,Color> px=(x,t,w,h,c)=>{
            using(var b=new SolidBrush(c))g.FillRectangle(b,13+x*3,y+t*3,w*3,h*3);
        };
        var fur=Color.FromArgb(255,141,15);var glow=Color.FromArgb(255,202,72);
        var ink=Color.FromArgb(12,18,42);
        for(int i=0;i<4;i++){
            px(2,1+i,1+i,1,fur);px(13-i,1+i,1+i,1,fur);
        }
        px(2,4,12,11,fur);px(1,5,14,9,fur);px(0,7,16,5,fur);
        px(5,4,6,1,glow);px(3,6,10,7,ink);px(2,7,12,5,ink);
        if(state=="idle"||state=="power"){
            px(4,10,3,1,Color.White);px(9,10,3,1,light);
            LabelAt(g,state=="idle"?"z":"☾",50,y+(frame%3)*2,13,light,true);
        }else if(state=="retry"){
            for(int i=0;i<3;i++)px(4+i*3,frame%3==i?8:10,2,1,light);
        }else if(state=="fail"||state=="wait"||state=="unknown"){
            px(7,7,2,3,light);if(frame%4!=0)px(7,11,2,1,light);
        }else if(state=="done"){
            for(int i=0;i<6;i++)px(5+i,i<2?9+i:13-i,2,1,light);
        }else{
            px(5,8,1,1,Color.White);px(6,9,1,1,Color.White);px(5,10,1,1,Color.White);
            if(frame%4<2)px(8,10,3,1,light);
            px(3,14+frame%2,3,1,glow);px(10,15-frame%2,3,1,glow);
        }
    }
    protected override void OnPaint(PaintEventArgs e){
        base.OnPaint(e);
        var g=e.Graphics;
        g.ScaleTransform(scale,scale);
        var white=Color.FromArgb(243,247,255);var dim=Color.FromArgb(166,181,207);
        if(Folded){
            using(var edge=new Pen(Color.FromArgb(69,85,110),1.2f))
            using(var path=new GraphicsPath()){
                path.AddArc(1,1,44,44,90,180);
                path.AddArc(131,1,44,44,270,180);
                path.CloseFigure();g.DrawPath(edge,path);
            }
            var saved=g.Save();
            g.TranslateTransform(2,1);g.ScaleTransform(2f/3,2f/3);
            Cat(g);g.Restore(saved);
            LabelAt(g,Status(),48,5,12,light,true);
            string counts=ActiveLabel+" "+active+"  ·  "+AlertLabel+" "+attention;
            LabelAt(g,counts,48,23,counts.Length>21?9:10,white);
            DrawArrow(g,154,15,dim);
            return;
        }
        using(var pen=new Pen(Color.FromArgb(57,69,95))){
            g.DrawRectangle(pen,0,0,283,183);
            g.DrawLine(pen,14,61,270,61);g.DrawLine(pen,14,123,270,123);
        }
        Cat(g);
        LabelAt(g,"Codex Monitor",72,10,15,white,true);LabelAt(g,Status(),72,33,12,light,true);
        DrawArrow(g,205,22,dim);
        LabelAt(g,"···",220,9,18,dim,true);LabelAt(g,"×",254,8,19,dim);
        string[] names={host.L("进行中","Active"),host.L("需关注","Alerts"),host.L("重试 · 24h","Retries · 24h")};
        string[] values={active,attention,retry};
        for(int i=0;i<3;i++){
            LabelAt(g,names[i],16+87*i,68,12,dim);
            LabelAt(g,values[i],16+87*i,86,22,i==1&&attention!="0"?Color.FromArgb(255,190,111):white,true);
        }
        LabelAt(g,host.L("今日 Token  ","Today  ")+tokens,15,132,tokens.Length>11?10:12,white,true);
        LabelAt(g,power=="off"?host.L("关机未启用","Shutdown off"):power=="on"?host.L("关机已启用","Armed"):power=="-"?"–":host.L("关机 ","Off ")+power+"s",180,132,12,power=="off"?dim:light,true);
        LabelAt(g,"GPU  "+gpu+"      "+host.L("显存  ","VRAM  ")+vram,15,156,12,dim);
    }
}
