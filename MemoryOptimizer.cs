// One-shot Windows x64 helper. No configurable command, target, file or service.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Threading;

[assembly: AssemblyTitle("Codex Monitor Memory Optimization")]
[assembly: AssemblyProduct("Codex Monitor")]
class MemoryOptimizer {
    const int Cancelled=10, Denied=11, Unsupported=12, Failed=13, Busy=14;
    const int SystemMemoryListInformation=80;
    enum MemoryCommand { EmptyWorkingSets=2, FlushModifiedList=3, PurgeStandbyList=4 }

    [StructLayout(LayoutKind.Sequential)]
    struct TokenPrivileges { public uint Count, Low; public int High; public uint Attributes; }
    [StructLayout(LayoutKind.Sequential)]
    struct Luid { public uint Low; public int High; }

    [DllImport("advapi32.dll", SetLastError=true)]
    static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool LookupPrivilegeValue(string system, string name, out Luid id);
    [DllImport("advapi32.dll", SetLastError=true)]
    static extern bool AdjustTokenPrivileges(IntPtr token, bool disable, ref TokenPrivileges privileges,
        uint length, IntPtr previous, IntPtr returned);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("ntdll.dll")] static extern int NtSetSystemInformation(int info, ref int value, int size);

    static bool EnablePrivilege() {
        Luid id;
        IntPtr token;
        if(!LookupPrivilegeValue(null,"SeProfileSingleProcessPrivilege",out id) ||
           !OpenProcessToken(GetCurrentProcess(),0x20,out token))return false;
        try {
            var p=new TokenPrivileges { Count=1, Low=id.Low, High=id.High, Attributes=2 };
            return AdjustTokenPrivileges(token,false,ref p,0,IntPtr.Zero,IntPtr.Zero)
                && Marshal.GetLastWin32Error()==0;
        } finally { CloseHandle(token); }
    }

    // Fail fast. Exit codes 22..24 indicate the first unsuccessful stage.
    internal static int Apply(Func<int,int> submit) {
        foreach(var op in new[]{MemoryCommand.EmptyWorkingSets,MemoryCommand.FlushModifiedList,
                                MemoryCommand.PurgeStandbyList})
            if(submit((int)op)<0)return 20+(int)op;
        return 0;
    }
    static int Submit(int command) {
        return NtSetSystemInformation(SystemMemoryListInformation,ref command,sizeof(int));
    }
    [STAThread] static int Main(string[] args) {
        if(args.Length!=1 || (args[0]!="--request" && args[0]!="--apply"))return Failed;
        try {
            using(var identity=WindowsIdentity.GetCurrent()){
                if(!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator)){
                    if(args[0]!="--request")return Denied;
                    var start=new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,"--apply"){
                        Verb="runas", UseShellExecute=true, WorkingDirectory=Environment.SystemDirectory,
                        WindowStyle=ProcessWindowStyle.Hidden
                    };
                    using(var child=Process.Start(start)){
                        if(child==null)return Failed;
                        child.WaitForExit();
                        return child.ExitCode;
                    }
                }
            }
            bool created;
            using(var gate=new Mutex(false,@"Local\CodexMonitor.Memory.Once",out created)){
                if(!created)return Busy;
                if(!EnablePrivilege())return Denied;
                return Apply(Submit);
            }
        } catch(Win32Exception e){return e.NativeErrorCode==1223?Cancelled:Failed;}
          catch(EntryPointNotFoundException){return Unsupported;}
          catch(Exception){return Failed;}
    }
}
