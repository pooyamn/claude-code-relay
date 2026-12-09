# Save an image of a window (it does not have to be in front) to a PNG, without activating it.
param([string]$TitleRx, [string]$Out, [string]$Process = 'chrome')
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public class UiaCap {
 [StructLayout(LayoutKind.Sequential)] public struct RECT { public int l,t,r,b; }
 [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h,out RECT r);
 [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h,IntPtr d,int flags);
 [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
'@
[void][UiaCap]::SetProcessDPIAware()
$proc=Get-Process $Process | Where-Object {$_.MainWindowTitle -match $TitleRx} | Select-Object -First 1
if (!$proc) { throw "no window matching $TitleRx" }
$r=New-Object UiaCap+RECT; [void][UiaCap]::GetWindowRect($proc.MainWindowHandle,[ref]$r)
$b=New-Object Drawing.Bitmap ($r.r-$r.l),($r.b-$r.t)
$g=[Drawing.Graphics]::FromImage($b); $hd=$g.GetHdc()
$ok=[UiaCap]::PrintWindow($proc.MainWindowHandle,$hd,2); $g.ReleaseHdc($hd); $g.Dispose()
if (!$ok) { throw 'window capture unavailable' }
$b.Save($Out,[Drawing.Imaging.ImageFormat]::Png); $b.Dispose(); "saved $Out"
