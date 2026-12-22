# Epys - builds the executable from the code (PyInstaller, packaging\epys.spec: Epys.exe).
#   build_exe.ps1            dist\Epys (closes only the Epys running from dist\Epys, with Epys.exe --quit)
#   build_exe.ps1 -Staging   dist\.nuovo\Epys with Epys still open: Fabrica swaps it in when Epys restarts
#                 -Fast      no --clean (quicker rebuild)
# Builds in %TEMP%\epys-build (outside OneDrive), with the Python of %LOCALAPPDATA%\Epys\buildenv (aggiorna.ps1).
param([switch]$Staging, [switch]$Fast)
$ErrorActionPreference = "Stop"
# without a window (Fabrica) the output goes to a log: programs' stderr must not stop the script
if ($env:FOLIO_HIDDEN_RUN) { $ErrorActionPreference = "Continue" }
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = Join-Path $env:LOCALAPPDATA "Epys\buildenv\Scripts\python.exe"
if (-not (Test-Path $Py)) { throw "Build environment not found: run aggiorna.ps1 first." }
$BuildRoot = Join-Path $env:TEMP "epys-build"
$Out = Join-Path $BuildRoot "dist"
$Work = Join-Path $BuildRoot "work"
$Built = Join-Path $Out "Epys"
$Dist = Join-Path $AppDir "dist\Epys"
$Marker = ".epys-install"

function Copy-Tree([string]$From, [string]$To) {
    New-Item -ItemType Directory -Force -Path $To | Out-Null
    & robocopy $From $To /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy $From -> $To failed (exit code $LASTEXITCODE)." }
    $global:LASTEXITCODE = 0
    Set-Content -LiteralPath (Join-Path $To $Marker) -Value "Epys install folder: replaced wholesale on update" -Encoding ASCII
}

function Get-DevEpys {
    @(Get-Process -Name "Epys" -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -and $_.Path.StartsWith($Dist + "\", [StringComparison]::OrdinalIgnoreCase) })
}

Write-Host "== Epys: building the executable ==" -ForegroundColor DarkYellow
& $Py -m pip install pyinstaller --quiet --disable-pip-version-check
Remove-Item -LiteralPath $Built -Recurse -Force -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $Out, $Work | Out-Null
$PiArgs = @((Join-Path $AppDir "packaging\epys.spec"), "--noconfirm", "--distpath", $Out, "--workpath", $Work)
if (-not $Fast) { $PiArgs += "--clean" }
Push-Location $AppDir
try {
    & $Py -m PyInstaller @PiArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller returned an error." }
} finally { Pop-Location }
foreach ($f in @("Epys.exe")) {
    if (-not (Test-Path (Join-Path $Built $f))) { throw "$f not found after the build." }
}

if ($Staging) {
    $Target = Join-Path $AppDir "dist\.nuovo\Epys"
    Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Tree $Built $Target
    Write-Host "New executable ready in $Target (swapped in when Epys restarts)." -ForegroundColor Green
} else {
    # only the development copy (dist\Epys): the copy installed with the Setup is left alone
    if ((Get-DevEpys).Count -gt 0) {
        Write-Host "Closing Epys (dist\Epys)..."
        $DevExe = Join-Path $Dist "Epys.exe"
        if (Test-Path $DevExe) { Start-Process -FilePath $DevExe -ArgumentList "--quit" -WindowStyle Hidden }
        $End = (Get-Date).AddSeconds(30)
        while ((Get-DevEpys).Count -gt 0 -and (Get-Date) -lt $End) { Start-Sleep -Milliseconds 300 }
        $Left = Get-DevEpys
        if ($Left.Count -gt 0) {
            Write-Host "Epys did not close in 30 s: stopping it." -ForegroundColor Yellow
            $Left | Stop-Process -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 1
        }
    }
    Copy-Tree $Built $Dist
    $Exe = Join-Path $Dist "Epys.exe"
    # Start menu: "Epys (sviluppo)", so it never replaces "Epys" of the copy installed with the Setup
    $Shell = New-Object -ComObject WScript.Shell
    $Programs = [Environment]::GetFolderPath("Programs")
    $OldLnk = Join-Path $Programs "Epys.lnk"
    if (Test-Path $OldLnk) {
        try {
            if ($Shell.CreateShortcut($OldLnk).TargetPath -ieq $Exe) {
                Remove-Item -LiteralPath $OldLnk -Force -ErrorAction Stop
                Write-Host "Removed old shortcut: $OldLnk"
            }
        } catch { Write-Host "Could not remove $OldLnk" -ForegroundColor Yellow }
    }
    $l = Join-Path $Programs "Epys (sviluppo).lnk"
    $s = $Shell.CreateShortcut($l)
    $s.TargetPath       = $Exe
    $s.WorkingDirectory = $Dist
    $s.IconLocation     = "$Exe,0"
    $s.Description      = "Epys (development copy)"
    $s.Save()
    Write-Host "Shortcut: $l"
    Write-Host "New executable ready in $Dist" -ForegroundColor Green
}
