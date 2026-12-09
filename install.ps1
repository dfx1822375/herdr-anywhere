param(
  [switch]$IncludePrograms,
  [switch]$SkipCompileAlertExe,
  [string]$TargetDir = (Join-Path $env:USERPROFILE ".config\herdr-app")
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "==> Installing Herdr Anywhere into $TargetDir" -ForegroundColor Cyan

$LayoutsDst = Join-Path $TargetDir "layouts"
$ModsDst = Join-Path $TargetDir "mods"
$ThemesDst = Join-Path $TargetDir "themes"
New-Item -ItemType Directory -Force -Path $LayoutsDst, $ModsDst, $ThemesDst | Out-Null

# 1. Install layout and its dark theme
Copy-Item -Force (Join-Path $RepoRoot "themes\herdr-workbench.json") (Join-Path $ThemesDst "herdr-workbench.json")
Copy-Item -Force (Join-Path $RepoRoot "layouts\herdr-anywhere.json") (Join-Path $LayoutsDst "herdr-anywhere.json")
Write-Host "  [+] layouts\herdr-anywhere.json"

# 2. Install the custom mods (never touches shared.json, data/, or built-in mods)
$Mods = @("cli-projects", "cli-tabs", "cli-pane", "cli-usage", "cli-alert-history", "cli-t3-sync", "cli-quota")
foreach ($m in $Mods) {
  $src = Join-Path $RepoRoot "mods\$m"
  $dst = Join-Path $ModsDst $m
  New-Item -ItemType Directory -Force -Path $dst | Out-Null
  Get-ChildItem -Path (Join-Path $src "*") -File -Exclude "test_*.py" | ForEach-Object {
    $fileDst = Join-Path $dst $_.Name
    if ($m -ne "cli-projects" -or $_.Name -ne "catalog.js" -or !(Test-Path $fileDst)) {
      Copy-Item -Force $_.FullName $fileDst
    }
  }
  Write-Host "  [+] mods\$m"
}

$ProjectIconsDst = Join-Path $ModsDst "cli-projects\icons"
New-Item -ItemType Directory -Force -Path $ProjectIconsDst | Out-Null
Copy-Item -Recurse -Force (Join-Path $RepoRoot "mods\cli-projects\icons\*") $ProjectIconsDst

# 3. Optionally install programs.json (with backup if one already exists)
if ($IncludePrograms) {
  $progDst = Join-Path $TargetDir "programs.json"
  if (Test-Path $progDst) {
    $bak = "$progDst.bak-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    Copy-Item -Force $progDst $bak
    Write-Host "  [i] Backed up existing programs.json -> $bak" -ForegroundColor Yellow
  }
  Copy-Item -Force (Join-Path $RepoRoot "programs.json") $progDst
  Write-Host "  [+] programs.json (safer high-autonomy presets)"
}

# 4. Optionally compile focus-alert.cs -> focus-alert.exe for faster Windows Toast activation
if (-not $SkipCompileAlertExe) {
  $csPath = Join-Path $ModsDst "cli-tabs\focus-alert.cs"
  $exePath = Join-Path $ModsDst "cli-tabs\focus-alert.exe"
  $cscCandidates = @(
    "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe"
  )
  $csc = $cscCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
  if ($csc -and (Test-Path $csPath)) {
    try {
      & $csc /nologo /target:winexe /out:$exePath $csPath | Out-Null
      if (Test-Path $exePath) {
        Write-Host "  [+] Compiled mods\cli-tabs\focus-alert.exe"
      }
    } catch {
      Write-Host "  [!] Optional csc.exe compile skipped (will fall back to focus-alert.vbs): $_" -ForegroundColor Yellow
    }
  } else {
    Write-Host "  [i] .NET csc.exe not found; notifications will use focus-alert.vbs fallback." -ForegroundColor Yellow
  }
}

# 5. Run herdr-app check if installed
$HerdrExe = Join-Path $env:LOCALAPPDATA "Programs\herdr-app\herdr-app.exe"
if (Test-Path $HerdrExe) {
  Write-Host "==> Running herdr-app check..." -ForegroundColor Cyan
  foreach ($m in $Mods) {
    $modPath = Join-Path $ModsDst $m
    $check = Start-Process -FilePath $HerdrExe -ArgumentList "check", ('"{0}"' -f $modPath) -NoNewWindow -Wait -PassThru
    if ($check.ExitCode -ne 0) {
      throw "Herdr mod validation failed: $m"
    }
  }
}

Write-Host ""
Write-Host "Done! Open Herdr and press Ctrl+Shift+L to switch to 'herdr-anywhere'." -ForegroundColor Green
Write-Host "Optional (WSL): run ./herdr-t3-bridge/install.sh to enable T3 mobile sync & Antigravity quota." -ForegroundColor Gray
