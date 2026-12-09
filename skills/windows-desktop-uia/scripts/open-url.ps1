# Open a URL as a new tab in the existing Chrome window (with its sign-ins). This brings Chrome forward:
# use only when Pouya asked for browser work.
param([string]$Url)
Start-Process -FilePath "C:\Program Files\Google\Chrome\Application\chrome.exe" -ArgumentList $Url
