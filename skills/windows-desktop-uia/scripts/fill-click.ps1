# Set edit fields by accessible name (JSON {"Name": "value"}) and/or invoke a button by name. No keystrokes,
# no focus change: UIA ValuePattern/InvokePattern only.
param([string]$TitleRx, [string]$Json, [string]$Click)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes
$e=[System.Windows.Automation.AutomationElement]; $tree=[System.Windows.Automation.TreeScope]
$proc=Get-Process chrome | Where-Object {$_.MainWindowTitle -match $TitleRx} | Select-Object -First 1
if (!$proc) { throw "no window $TitleRx" }
$win=$e::FromHandle($proc.MainWindowHandle)
$dc=[System.Windows.Automation.PropertyCondition]::new($e::ControlTypeProperty,[System.Windows.Automation.ControlType]::Document)
$doc=$win.FindFirst($tree::Descendants,$dc)
function find($type, $name) {
  $c=[System.Windows.Automation.AndCondition]::new(
    [System.Windows.Automation.PropertyCondition]::new($e::ControlTypeProperty,[System.Windows.Automation.ControlType]::$type),
    [System.Windows.Automation.PropertyCondition]::new($e::NameProperty,$name))
  $x=$doc.FindFirst($tree::Descendants,$c); if (!$x) { throw "not found: $type $name" }; $x }
if ($Json) {
  $vals = $Json | ConvertFrom-Json
  foreach ($p in $vals.PSObject.Properties) {
    $f = find 'Edit' $p.Name
    $f.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($p.Value)
    "set " + $p.Name
  }
}
if ($Click) { (find 'Button' $Click).GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); "clicked $Click" }
