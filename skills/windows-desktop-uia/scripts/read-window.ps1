# Read a window's page through UI Automation: edits, buttons and text, by accessible name. Read-only.
# Usage: -TitleRx '<window title regex>' (process: chrome)
param([string]$TitleRx)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes
$e=[System.Windows.Automation.AutomationElement]; $tree=[System.Windows.Automation.TreeScope]
$proc=Get-Process chrome | Where-Object {$_.MainWindowTitle -match $TitleRx} | Select-Object -First 1
if (!$proc) { "NO WINDOW matching $TitleRx"; (Get-Process chrome | ?{$_.MainWindowTitle}).MainWindowTitle; exit }
"WINDOW: " + $proc.MainWindowTitle
$win=$e::FromHandle($proc.MainWindowHandle)
$dc=[System.Windows.Automation.PropertyCondition]::new($e::ControlTypeProperty,[System.Windows.Automation.ControlType]::Document)
$doc=$win.FindFirst($tree::Descendants,$dc)
foreach ($t in 'Edit','Button','Text') {
  $c=[System.Windows.Automation.PropertyCondition]::new($e::ControlTypeProperty,[System.Windows.Automation.ControlType]::$t)
  foreach ($x in $doc.FindAll($tree::Descendants,$c)) { $n=$x.Current.Name; if ($n -and $n.Length -lt 90) { "$t | $n" } }
}
