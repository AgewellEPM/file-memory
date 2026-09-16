param(
  [string]$ConfigPath = "$env:LOCALAPPDATA\LIST\Activity\config.json",
  [switch]$Once
)

$ErrorActionPreference = "Stop"
$collectorVersion = "1"
$instanceId = [Guid]::NewGuid().ToString()
$startedAt = [DateTimeOffset]::Now
$script:LastSignature = ""
$script:DroppedEvents = 0
$script:LastDeliveryError = ""
$utf8 = New-Object System.Text.UTF8Encoding($false)

if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
  throw "LIST activity config is missing: $ConfigPath"
}
$config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$root = Split-Path -Parent $ConfigPath
$queuePath = Join-Path $root "pending-events.jsonl"
$keyPath = Join-Path $root "client_ed25519"
$knownHostsPath = Join-Path $root "known_hosts"
$pidPath = Join-Path $root "collector.pid"
$sampleInterval = [Math]::Max(2, [int]$config.sample_interval_seconds)
$deliveryInterval = [Math]::Max($sampleInterval, [int]$config.delivery_interval_seconds)

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class ListActivityNative {
    [StructLayout(LayoutKind.Sequential)]
    public struct LASTINPUTINFO {
        public uint cbSize;
        public uint dwTime;
    }

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    [DllImport("user32.dll")]
    public static extern bool GetLastInputInfo(ref LASTINPUTINFO info);

    [DllImport("kernel32.dll")]
    public static extern ulong GetTickCount64();
}
"@

function New-Event([string]$Type, $Context, [hashtable]$Payload = @{}) {
  $event = [ordered]@{
    event_uuid = [Guid]::NewGuid().ToString()
    source = "list-windows"
    machine_id = [string]$config.machine_id
    machine_name = [string]$config.machine_name
    platform = "windows"
    instance_id = $instanceId
    event_type = $Type
    occurred_at = [DateTimeOffset]::Now.ToString("o")
    monotonic_seconds = [ListActivityNative]::GetTickCount64() / 1000.0
    confidence = 1.0
    payload = $Payload
  }
  if ($null -ne $Context) {
    if ($Context.App) { $event.app = $Context.App }
    if ($Context.ProcessId) { $event.process_id = $Context.ProcessId }
    if ($Context.Title) { $event.window_title = $Context.Title }
    $event.idle_seconds = $Context.IdleSeconds
  }
  return [PSCustomObject]$event
}

function Add-QueueEvent($Event) {
  try {
    $line = ($Event | ConvertTo-Json -Compress -Depth 8) + "`n"
    [IO.File]::AppendAllText($queuePath, $line, $utf8)
    $lines = @(
      Get-Content -LiteralPath $queuePath -Encoding UTF8 -ErrorAction SilentlyContinue
    )
    if ($lines.Count -gt 10000) {
      $kept = $lines | Select-Object -Last 10000
      [IO.File]::WriteAllLines($queuePath, $kept, $utf8)
      $script:DroppedEvents += ($lines.Count - 10000)
    }
  } catch {
    $script:DroppedEvents += 1
  }
}

function Get-Context {
  $window = [ListActivityNative]::GetForegroundWindow()
  $builder = New-Object Text.StringBuilder 2048
  [void][ListActivityNative]::GetWindowText($window, $builder, $builder.Capacity)
  [uint32]$processId = 0
  [void][ListActivityNative]::GetWindowThreadProcessId($window, [ref]$processId)
  $app = $null
  if ($processId -gt 0) {
    try { $app = (Get-Process -Id $processId -ErrorAction Stop).ProcessName } catch {}
  }
  $input = New-Object ListActivityNative+LASTINPUTINFO
  $input.cbSize = [Runtime.InteropServices.Marshal]::SizeOf($input)
  $idle = 0.0
  if ([ListActivityNative]::GetLastInputInfo([ref]$input)) {
    $elapsed = ([ListActivityNative]::GetTickCount64() - [uint64]$input.dwTime) -band 0xffffffffL
    $idle = $elapsed / 1000.0
  }
  return [PSCustomObject]@{
    App = $app
    ProcessId = [int]$processId
    Title = $builder.ToString()
    IdleSeconds = $idle
  }
}

function New-Heartbeat {
  return [ordered]@{
    source = "list-windows"
    instance_id = $instanceId
    collector_version = $collectorVersion
    started_at = $startedAt.ToString("o")
    observed_at = [DateTimeOffset]::Now.ToString("o")
    monotonic_seconds = [ListActivityNative]::GetTickCount64() / 1000.0
    status = "running"
    permissions = @{ foreground_window = $true; idle_time = $true }
    details = @{
      sample_interval = $sampleInterval
      transport = "key-pinned-ssh"
      guest = "Windows 11"
    }
    dropped_events = $script:DroppedEvents
  }
}

function Quote-Argument([string]$Value) {
  return '"' + $Value.Replace('"', '\"') + '"'
}

function Send-Pending {
  if (-not (Test-Path -LiteralPath $queuePath)) { return $true }
  $lines = @(
    Get-Content -LiteralPath $queuePath -Encoding UTF8 |
      Where-Object { $_.Trim() }
  )
  if ($lines.Count -eq 0) { return $true }
  $take = [Math]::Min(200, $lines.Count)
  $events = @()
  for ($index = 0; $index -lt $take; $index++) {
    try { $events += ($lines[$index] | ConvertFrom-Json) } catch { $script:DroppedEvents += 1 }
  }
  $envelope = [ordered]@{
    schema = "list.activity-batch.v1"
    events = @($events)
    heartbeat = New-Heartbeat
  }
  $payload = $envelope | ConvertTo-Json -Compress -Depth 10
  $ssh = (Get-Command ssh.exe -ErrorAction Stop).Source
  $arguments = @(
    "-T", "-F", "NUL", "-i", $keyPath,
    "-o", "UserKnownHostsFile=$knownHostsPath",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "PasswordAuthentication=no",
    "-o", "KbdInteractiveAuthentication=no",
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=5",
    "-p", [string]$config.port,
    "$($config.host_user)@$($config.host)", "list-activity-v1"
  )
  $start = New-Object Diagnostics.ProcessStartInfo
  $start.FileName = $ssh
  $start.Arguments = ($arguments | ForEach-Object { Quote-Argument ([string]$_) }) -join " "
  $start.UseShellExecute = $false
  $start.CreateNoWindow = $true
  $start.RedirectStandardInput = $true
  $start.RedirectStandardOutput = $true
  $start.RedirectStandardError = $true
  $process = New-Object Diagnostics.Process
  $process.StartInfo = $start
  [void]$process.Start()
  # Windows PowerShell otherwise uses the active ANSI code page for its
  # StreamWriter. Write bytes to the pipe directly: this also works on the
  # guest's older .NET runtime, which has no StandardInputEncoding property.
  $payloadBytes = $utf8.GetBytes($payload)
  $process.StandardInput.BaseStream.Write($payloadBytes, 0, $payloadBytes.Length)
  $process.StandardInput.BaseStream.Flush()
  $process.StandardInput.Close()
  $stdout = $process.StandardOutput.ReadToEnd()
  $stderr = $process.StandardError.ReadToEnd()
  $process.WaitForExit()
  if ($process.ExitCode -ne 0) {
    $script:LastDeliveryError = ($stderr + "`n" + $stdout).Trim()
    return $false
  }
  $script:LastDeliveryError = ""
  $remaining = if ($take -lt $lines.Count) { @($lines[$take..($lines.Count - 1)]) } else { @() }
  if ($remaining.Count -gt 0) {
    [IO.File]::WriteAllLines($queuePath, [string[]]$remaining, $utf8)
  } else {
    [IO.File]::WriteAllText($queuePath, "", $utf8)
  }
  return $true
}

[IO.File]::WriteAllText($pidPath, ([string]$PID), $utf8)
try {
  Add-QueueEvent (New-Event "collector_started" $null @{
    collector_version = $collectorVersion
    sample_interval = $sampleInterval
  })
  $lastDelivery = [DateTime]::MinValue
  do {
    try {
      $context = Get-Context
      $signature = "$($context.ProcessId)|$($context.Title)"
      if ($signature -ne $script:LastSignature) {
        Add-QueueEvent (New-Event "app_activated" $context @{ context_changed = $true })
        $script:LastSignature = $signature
      }
      Add-QueueEvent (New-Event "snapshot" $context @{ context_changed = $false })
      if ($Once -or ([DateTime]::UtcNow - $lastDelivery).TotalSeconds -ge $deliveryInterval) {
        $sent = Send-Pending
        $lastDelivery = [DateTime]::UtcNow
        if ($Once) {
          if ($sent) { exit 0 }
          [Console]::Error.WriteLine("LIST SSH delivery failed: " + $script:LastDeliveryError)
          exit 2
        }
      }
    } catch {
      $script:DroppedEvents += 1
      if ($Once) {
        [Console]::Error.WriteLine("LIST collector exception: " + $_.Exception.ToString())
        exit 3
      }
    }
    Start-Sleep -Seconds $sampleInterval
  } while ($true)
} finally {
  try {
    if ((Get-Content -LiteralPath $pidPath -Raw -ErrorAction SilentlyContinue) -eq [string]$PID) {
      Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
    }
  } catch {}
}
