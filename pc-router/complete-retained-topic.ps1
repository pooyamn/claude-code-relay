param(
 [Parameter(Mandatory=$true)][ValidateRange(1,2147483647)][long]$SourceUpdate,
 [Parameter(Mandatory=$true)][guid]$SourceThreadId
)
$ErrorActionPreference='Stop'
$root='C:\ProgramData\KhadangRouter'
$native='C:\ProgramData\OracovaNativeRemote'
$who=[Security.Principal.WindowsIdentity]::GetCurrent()
if($env:COMPUTERNAME -ne 'DESKTOP-8SO9HDK' -or -not ([Security.Principal.WindowsPrincipal]::new($who)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'PC controller maintenance required'}
if(Test-Path "$native\topic-request-$SourceUpdate"){throw 'Earlier enrollment exists. Reconcile its retained result.'}
$folder="$root\state\topic-requests"
if(-not (Test-Path $folder)){
 [IO.Directory]::CreateDirectory($folder)|Out-Null
 Set-Acl $folder (Get-Acl "$native\topic-automation-20261013")
}
$base=Join-Path $folder ([string]$SourceUpdate)
if(-not (Test-Path "$base.result") -and -not (Test-Path "$base.submitted")){
 $file=[IO.File]::Open("$base.submitted",'CreateNew','Write','None')
 try{$bytes=[Text.Encoding]::ASCII.GetBytes($SourceThreadId.ToString('D'));$file.Write($bytes,0,$bytes.Length);$file.Flush($true)}finally{$file.Dispose()}
 Set-Acl "$base.submitted" (Get-Acl "$root\config.json")
 Copy-Item "$base.submitted" "$base.preparing"
 Set-Acl "$base.preparing" (Get-Acl "$root\config.json")
 [IO.File]::Move("$base.preparing","$base.request")
}
$end=[DateTimeOffset]::UtcNow.AddSeconds(70)
do{
 if(Test-Path "$base.result"){
  $result=[IO.File]::ReadAllText("$base.result")|ConvertFrom-Json
  $s=[IO.File]::ReadAllText("$root\state\status.json")|ConvertFrom-Json
  $route=@($s.nativeSessions|Where-Object {$_.binding.ThreadId -eq $result.Binding.ThreadId -and $_.binding.Chat -eq $result.Binding.Chat -and $_.binding.Topic -eq $result.Binding.Topic})
  if($route.Count -eq 1 -and $route[0].nativeConnected -and -not $route[0].held -and [DateTimeOffset]$s.at -gt [DateTimeOffset]::UtcNow.AddMinutes(-1)){
   $result|ConvertTo-Json -Depth 8 -Compress;return
  }
 }
 if(Test-Path "$base.failure"){throw ("Retained topic receipt "+[IO.File]::ReadAllText("$base.failure"))}
 Start-Sleep -Milliseconds 300
}while([DateTimeOffset]::UtcNow -lt $end)
throw "Request $SourceUpdate retained. Inspect its existing receipt before further action."
