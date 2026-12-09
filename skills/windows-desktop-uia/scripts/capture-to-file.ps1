# Find the first text/value on the page matching -Rx and write it to -Out (for secrets shown once).
# Prints only the length, never the value. Move it into its destination, then delete -Out.
param([string]$TitleRx, [string]$Rx, [string]$Out)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes
$e=[System.Windows.Automation.AutomationElement]; $tree=[System.Windows.Automation.TreeScope]
$proc=Get-Process chrome | Where-Object {$_.MainWindowTitle -match $TitleRx} | Select-Object -First 1
$win=$e::FromHandle($proc.MainWindowHandle)
$dc=[System.Windows.Automation.PropertyCondition]::new($e::ControlTypeProperty,[System.Windows.Automation.ControlType]::Document)
$doc=$win.FindFirst($tree::Descendants,$dc)
$hit=$null
foreach ($x in $doc.FindAll($tree::Descendants,[System.Windows.Automation.Condition]::TrueCondition)) {
  $n=$x.Current.Name; if ($n -match $Rx) { $hit=$Matches[0]; break }
  try { $v=$x.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value; if ($v -match $Rx) { $hit=$Matches[0]; break } } catch {}
}
if ($hit) { [IO.File]::WriteAllText($Out, $hit); "FOUND (" + $hit.Length + " chars, written to file)" } else { "NOT FOUND"; "WINDOW: " + $proc.MainWindowTitle }
