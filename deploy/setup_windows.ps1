# Run from the douyin-hdsi root:
#   powershell -ExecutionPolicy Bypass -File deploy\setup_windows.ps1 `
#     -Engine D:\Tools\astrbot_plugin_douyin_dm -DataDir D:\Tools\douyin-data
param(
  [string]$Engine = "D:\Tools\astrbot_plugin_douyin_dm",
  [string]$DataDir = "D:\Tools\douyin-data",
  [string]$KoishiInstance = "$env:APPDATA\Koishi\Desktop\data\instances\default",
  [bool]$InstallAdapter = $true,
  [switch]$StartAfterInstall
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Ensure-Engine {
  param([string]$Path)
  if (Test-Path (Join-Path $Path "mimi_douyin")) { return }
  if (Test-Path $Path) {
    $items = @(Get-ChildItem -Path $Path -Force -ErrorAction SilentlyContinue)
    if ($items.Count -eq 0) {
      Write-Host "Removing empty directory left by a failed attempt ..."
      Remove-Item -Path $Path -Recurse -Force
    } else {
      throw "Directory $Path exists but has no mimi_douyin. Choose another -Engine path or clean it manually."
    }
  }

  $zip = Join-Path $env:TEMP "astrbot_plugin_douyin_dm-main.zip"
  $urls = @(
    "https://ghproxy.net/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip",
    "https://gh-proxy.com/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip"
  )
  $downloaded = $false
  foreach ($url in $urls) {
    try {
      Write-Host "Downloading Douyin engine: $url"
      Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 180
      if ((Get-Item $zip -ErrorAction Stop).Length -ge 100000) { $downloaded = $true; break }
    } catch {
      Write-Host "Mirror failed: $($_.Exception.Message)"
    }
  }
  if (-not $downloaded) {
    throw "Engine download failed. Download https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip manually and extract it to $Path."
  }

  $tmp = Join-Path $env:TEMP ("douyin-engine-" + [guid]::NewGuid().ToString("N"))
  Expand-Archive -Path $zip -DestinationPath $tmp -Force
  $root = Get-ChildItem -Path $tmp -Directory | Select-Object -First 1
  if (-not $root -or -not (Test-Path (Join-Path $root.FullName "mimi_douyin"))) {
    throw "The downloaded zip has an unexpected layout (no mimi_douyin)."
  }
  New-Item -ItemType Directory -Path (Split-Path $Path) -Force | Out-Null
  Move-Item -Path $root.FullName -Destination $Path
  Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

$BundledPython = Join-Path $Root "runtime\python\python.exe"
$Wheels = Join-Path $Root "vendor\wheels"
if (Test-Path $BundledPython) {
  $PythonExe = $BundledPython
  Write-Host "Using bundled Python 3.12 (no system Python needed) ..."
  & $PythonExe -m pip install --no-index --find-links $Wheels --disable-pip-version-check -r bridge\requirements.txt
  if ($LASTEXITCODE -ne 0) { throw "Bundled Python dependency install failed. Send me the output above." }
} else {
  $PythonLauncher = $null
  if (Get-Command py -ErrorAction SilentlyContinue) { $PythonLauncher = "py" }
  elseif (Get-Command python -ErrorAction SilentlyContinue) { $PythonLauncher = "python" }
  if (-not $PythonLauncher) {
    Write-Host "No bundled Python and no system Python found. Download the full package again." -ForegroundColor Red
    Read-Host "Press Enter to exit"
    throw "Python runtime missing"
  }
  if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment .venv ..."
    if ($PythonLauncher -eq "py") { & py -3 -m venv .venv }
    else { & python -m venv .venv }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path ".venv\Scripts\python.exe")) {
      throw "Failed to create .venv."
    }
  }
  $PythonExe = Join-Path $Root ".venv\Scripts\python.exe"
  & $PythonExe -m pip install --disable-pip-version-check -r bridge\requirements.txt
  if ($LASTEXITCODE -ne 0) { throw "Dependency install failed." }
}

Ensure-Engine -Path $Engine

Write-Host "Installing and checking browser dependencies ..."
& $PythonExe bridge\koishi_bridge.py `
  --engine $Engine --data-dir $DataDir --install-deps

if ($InstallAdapter) {
  $tgz = Join-Path $Root "release\koishi-plugin-adapter-douyin-dm-0.1.5.tgz"
  if ((Test-Path $KoishiInstance) -and (Test-Path $tgz) -and (Get-Command node -ErrorAction SilentlyContinue)) {
    $yarn = Get-ChildItem "$KoishiInstance\.yarn\releases\yarn-*.cjs" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($yarn) {
      $tgzUri = "koishi-plugin-adapter-douyin-dm@file:" + ($tgz -replace '\\', '/')
      $ConfigPath = Join-Path $KoishiInstance "koishi.yml"
      $ConfigBackup = $null
      if (Test-Path $ConfigPath) { $ConfigBackup = [System.IO.File]::ReadAllBytes($ConfigPath) }
      Write-Host "Installing the adapter into the Koishi instance ..."
      Push-Location $KoishiInstance
      try {
        & node $yarn.FullName remove "koishi-plugin-adapter-douyin-dm" 2>$null
        & node $yarn.FullName add $tgzUri --exact
        if ($LASTEXITCODE -ne 0) { throw "yarn add returned $LASTEXITCODE" }
        if ($null -ne $ConfigBackup -and (Test-Path $ConfigPath)) {
          $Now = [System.IO.File]::ReadAllBytes($ConfigPath)
          if ([Convert]::ToBase64String($Now) -ne [Convert]::ToBase64String($ConfigBackup)) {
            [System.IO.File]::WriteAllBytes($ConfigPath, $ConfigBackup)
            Write-Host "Restored koishi.yml (install had changed it)."
          }
        }
        Write-Host "Adapter installed; existing plugin config preserved."
      } catch {
        Write-Host "Adapter auto-install failed: $($_.Exception.Message)"
        $manual = 'node "{0}" add "{1}" --exact' -f $yarn.FullName, $tgzUri
        Write-Host "Run manually: $manual"
      } finally {
        Pop-Location
      }
    } else {
      Write-Host "Koishi yarn not found; skipping adapter install."
    }
  } else {
    Write-Host "Koishi instance or adapter tgz not found; skipping adapter install."
  }
}

Write-Host ""
Write-Host "Done. Double-click deploy\start_bridge.bat, or run:"
Write-Host "  powershell -ExecutionPolicy Bypass -File deploy\start_bridge.ps1 -Engine `"$Engine`" -DataDir `"$DataDir`""

if ($StartAfterInstall) {
  Write-Host "Starting the bridge in a new window ..."
  $startScript = Join-Path $Root "deploy\start_bridge.ps1"
  Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit", "-ExecutionPolicy", "Bypass", "-File", $startScript,
    "-Engine", $Engine, "-DataDir", $DataDir, "-NoBrowser"
  ) -WorkingDirectory $Root
  $tokenFile = Join-Path $DataDir "bridge-token"
  for ($i = 0; $i -lt 20 -and -not (Test-Path $tokenFile); $i++) { Start-Sleep -Milliseconds 500 }
  if (Test-Path $tokenFile) {
    $token = (Get-Content $tokenFile -Raw).Trim()
    Start-Process ("http://127.0.0.1:8788/setup?token=" + [uri]::EscapeDataString($token))
  } else {
    Start-Process "http://127.0.0.1:8788/setup"
  }
}
