param(
  [ValidateSet("Install", "Uninstall")][string]$Action = "Install",
  [string]$BundlePath = $PSScriptRoot
)

$ErrorActionPreference = "Stop"
$installRoot = Join-Path $env:LOCALAPPDATA "LIST\Activity"
$collectorPath = Join-Path $installRoot "ListActivityCollector.ps1"
$configPath = Join-Path $installRoot "config.json"
$pidPath = Join-Path $installRoot "collector.pid"
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

function Stop-InstalledCollector {
  if (-not (Test-Path -LiteralPath $pidPath -PathType Leaf)) { return }
  $collectorPid = [int](Get-Content -LiteralPath $pidPath -Raw)
  $owned = Get-CimInstance Win32_Process -Filter "ProcessId=$collectorPid" -ErrorAction SilentlyContinue
  if ($null -ne $owned -and $owned.CommandLine -like "*ListActivityCollector.ps1*") {
    Stop-Process -Id $collectorPid -Force -ErrorAction SilentlyContinue
  }
  Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
}

if ($Action -eq "Uninstall") {
  Stop-InstalledCollector
  Remove-ItemProperty -Path $runKey -Name "LISTActivityCollector" -ErrorAction SilentlyContinue
  Write-Host "LIST Windows activity collector removed from logon. Data remains at $installRoot"
  exit 0
}

$manifestPath = Join-Path $BundlePath "manifest.json"
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
  throw "LIST activity manifest is missing: $manifestPath"
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if ($manifest.schema -ne "list.windows-activity-bundle.v1") {
  throw "Unsupported LIST activity bundle schema"
}
foreach ($property in $manifest.files.PSObject.Properties) {
  $source = Join-Path $BundlePath $property.Name
  if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
    throw "Bundle file is missing: $($property.Name)"
  }
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $source).Hash.ToLowerInvariant()
  if ($actual -ne ([string]$property.Value.sha256).ToLowerInvariant()) {
    throw "Bundle digest mismatch: $($property.Name)"
  }
}

New-Item -ItemType Directory -Force -Path $installRoot | Out-Null
Stop-InstalledCollector
foreach ($name in @("ListActivityCollector.ps1", "config.json", "client_ed25519", "known_hosts")) {
  $source = Join-Path $BundlePath $name
  $destination = Join-Path $installRoot $name
  if (Test-Path -LiteralPath $destination -PathType Leaf) {
    $sourceHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $source).Hash
    $destinationHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $destination).Hash
    if ($sourceHash -eq $destinationHash) { continue }
    if ($name -eq "client_ed25519") {
      icacls.exe $destination /inheritance:r /grant:r "$env:USERNAME`:F" | Out-Null
    }
  }
  Copy-Item -Force -LiteralPath $source -Destination $destination
}
icacls.exe (Join-Path $installRoot "client_ed25519") /inheritance:r /grant:r "$env:USERNAME`:R" | Out-Null

$runCommand = "powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$collectorPath`" -ConfigPath `"$configPath`""
New-Item -Path $runKey -Force | Out-Null
New-ItemProperty -Path $runKey -Name "LISTActivityCollector" -PropertyType String -Value $runCommand -Force | Out-Null

& powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
  -File $collectorPath -ConfigPath $configPath -Once
if ($LASTEXITCODE -ne 0) {
  throw "LIST collector installed but its authenticated host delivery test failed"
}
Start-Process -FilePath "powershell.exe" -WindowStyle Hidden -ArgumentList @(
  "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
  "-File", $collectorPath, "-ConfigPath", $configPath
)
Write-Host "LIST Windows activity collector is installed, delivered a signed-in test batch, and is running."
