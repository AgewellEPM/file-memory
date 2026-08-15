param(
  [ValidateSet("Install", "Rollback")][string]$Action = "Install",
  [string]$Binary,
  [string]$DataDir = "$env:ProgramData\LIST\Data",
  [string]$Catalog = "$env:USERPROFILE\.file_memory\catalog.sqlite",
  [string]$PerslisRegistry = "$env:USERPROFILE\.perslis\legacy-registry.json",
  [string]$Version = "0.1.0-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))"
)

$ErrorActionPreference = "Stop"
$serviceName = "LISTCore"
$installRoot = Join-Path $env:ProgramFiles "LIST"
$releasesDir = Join-Path $installRoot "releases"
$currentFile = Join-Path $installRoot "current-release.txt"
$previousFile = Join-Path $installRoot "previous-release.txt"
$serviceEnvironment = @(
  "LIST_CORE_DATA_DIR=$DataDir",
  "LIST_LEGACY_CATALOG=$Catalog",
  "LIST_PERSLIS_REGISTRY=$PerslisRegistry",
  "LIST_CORE_BIND=127.0.0.1:47321"
)

function Wait-ListHealth {
  for ($attempt = 0; $attempt -lt 30; $attempt++) {
    try {
      $health = Invoke-RestMethod -Uri "http://127.0.0.1:47321/v1/health" -TimeoutSec 1
      if ($health.status -eq "ok") { return $true }
    } catch { Start-Sleep -Milliseconds 500 }
  }
  return $false
}

function Set-ListService([string]$ReleaseDir) {
  $target = Join-Path $ReleaseDir "list-core.exe"
  if (Get-Service -Name $serviceName -ErrorAction SilentlyContinue) {
    Stop-Service -Name $serviceName -Force -ErrorAction SilentlyContinue
    sc.exe config $serviceName binPath= "`"$target`" --windows-service" start= auto | Out-Null
  } else {
    sc.exe create $serviceName binPath= "`"$target`" --windows-service" start= auto DisplayName= "LIST Core" | Out-Null
    sc.exe description $serviceName "Durable indexing, evidence, and query service for LIST" | Out-Null
    sc.exe failure $serviceName reset= 86400 actions= restart/3000/restart/10000/restart/30000 | Out-Null
  }
  New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Services\$serviceName" -Name Environment -PropertyType MultiString -Value $serviceEnvironment -Force | Out-Null
  Start-Service -Name $serviceName
  if (-not (Wait-ListHealth)) { throw "LIST Core failed its health check" }
}

New-Item -ItemType Directory -Force -Path $releasesDir, $DataDir | Out-Null
if ($Action -eq "Rollback") {
  if (-not (Test-Path $previousFile)) { throw "No previous LIST Core release is available" }
  $rollbackDir = (Get-Content $previousFile -Raw).Trim()
  $currentDir = if (Test-Path $currentFile) { (Get-Content $currentFile -Raw).Trim() } else { "" }
  Set-ListService $rollbackDir
  Set-Content -Path $currentFile -Value $rollbackDir -NoNewline
  if ($currentDir) { Set-Content -Path $previousFile -Value $currentDir -NoNewline }
  Write-Host "Rolled back LIST Core to $rollbackDir"
  exit 0
}

if (-not $Binary -or -not (Test-Path $Binary -PathType Leaf)) { throw "-Binary must name a list-core.exe file" }
$releaseDir = Join-Path $releasesDir $Version
New-Item -ItemType Directory -Force -Path $releaseDir | Out-Null
$target = Join-Path $releaseDir "list-core.exe"
Copy-Item -Force $Binary $target

$oldDir = if (Test-Path $currentFile) { (Get-Content $currentFile -Raw).Trim() } else { "" }
try {
  Set-ListService $releaseDir
  if ($oldDir) { Set-Content -Path $previousFile -Value $oldDir -NoNewline }
  Set-Content -Path $currentFile -Value $releaseDir -NoNewline
} catch {
  if ($oldDir) { Set-ListService $oldDir }
  throw
}
Write-Host "LIST Core $Version is healthy at http://127.0.0.1:47321"
Write-Host "Rollback: .\install-list-core.ps1 -Action Rollback"
