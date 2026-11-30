# Install TikTok Streak Keeper on Windows into %USERPROFILE%\.tiktok-streak
# Run it from this folder:
#   powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = 'Stop'

$Src = Split-Path -Parent $MyInvocation.MyCommand.Path
$App = if ($env:TIKTOK_STREAK_HOME) { $env:TIKTOK_STREAK_HOME } else { Join-Path $env:USERPROFILE '.tiktok-streak' }

# --- find Python 3.8+ ---
$py = $null
foreach ($name in @('py', 'python', 'python3')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    $pyArgs = @()
    if ($name -eq 'py') { $pyArgs += '-3' }
    $pyArgs += @('-c', 'import sys; print(sys.executable if sys.version_info >= (3, 8) else "")')
    try { $out = & $cmd.Source @pyArgs 2>$null } catch { continue }
    if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out.Trim())) { $py = $out.Trim(); break }
}
if (-not $py) {
    throw 'Python 3.8+ was not found. Install it from https://www.python.org/downloads/ (check "Add python.exe to PATH"), then run this again.'
}

# --- check Brave ---
$brave = @(
    "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
    "${env:ProgramFiles(x86)}\BraveSoftware\Brave-Browser\Application\brave.exe",
    "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $brave) { Write-Warning 'Brave is not installed yet (https://brave.com). Install it before running streak login.' }

Write-Host "==> Installing into $App (python: $py)"
New-Item -ItemType Directory -Force -Path (Join-Path $App 'logs') | Out-Null
Copy-Item (Join-Path $Src 'streak.py') (Join-Path $App 'streak.py') -Force
$cfg = Join-Path $App 'config.json'
if (-not (Test-Path $cfg)) {
    Copy-Item (Join-Path $Src 'config.example.json') $cfg
    Write-Host '    created config.json from the example (edit it)'
}

# wrapper: streak.cmd <command>
$wrapper = "@echo off`r`n`"$py`" `"%~dp0streak.py`" %*`r`n"
[System.IO.File]::WriteAllText((Join-Path $App 'streak.cmd'), $wrapper, (New-Object System.Text.UTF8Encoding $false))

$s = Join-Path $App 'streak.cmd'
Write-Host ''
Write-Host 'Done. Next steps (in PowerShell):'
Write-Host "  1) & '$s' login       # Brave opens with a dedicated profile: log in to TikTok there, then close it"
Write-Host "  2) notepad '$cfg'      # add your friends' names"
Write-Host "  3) & '$s' check       # check Brave control & login"
Write-Host "  4) & '$s' test        # try it without actually sending"
Write-Host "  5) & '$s' enable      # turn on the automatic schedule (Task Scheduler)"
