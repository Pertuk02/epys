# Epys - after a change to the code: updates the dependencies, runs the tests and, if they pass, rebuilds the executable.
#   aggiorna.ps1 -NoBuild    only dependencies and tests
#   aggiorna.ps1 -Staging    new executable in dist\.nuovo with Epys open (Fabrica: "Aggiorna la mia copia")
#                -SkipTests  no tests, -Fast no --clean (quick rebuild)
# The Python environment is %LOCALAPPDATA%\Epys\buildenv (created the first time, Python 3.14).
param([switch]$NoBuild, [switch]$Staging, [switch]$SkipTests, [switch]$Fast)
$ErrorActionPreference = "Stop"
# without a window (Fabrica) the output goes to a log: programs' stderr must not stop the script
if ($env:FOLIO_HIDDEN_RUN) { $ErrorActionPreference = "Continue" }
$AppDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Env    = Join-Path $env:LOCALAPPDATA "Epys\buildenv"
$Py     = Join-Path $Env "Scripts\python.exe"

function Test-Python314([string]$Exe, [string[]]$PyArgs) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $Exe @PyArgs --version 2>&1 | Out-String
        return ($LASTEXITCODE -eq 0 -and $out -match "Python 3\.14\.")
    } catch { return $false } finally { $ErrorActionPreference = $old }
}

if (-not (Test-Path $Py)) {
    Write-Host "Creating the Python environment in $Env ..." -ForegroundColor DarkYellow
    $Base = $null
    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source -like "*\WindowsApps\*") { continue }
        if (Test-Python314 $cmd.Source @()) { $Base = @($cmd.Source); break }
    }
    if (-not $Base) {
        $PyL = Get-Command py -ErrorAction SilentlyContinue
        if ($PyL -and (Test-Python314 $PyL.Source @("-3.14"))) { $Base = @($PyL.Source, "-3.14") }
    }
    if (-not $Base) { throw "Python 3.14 not found: install it from python.org and run again." }
    New-Item -ItemType Directory -Force -Path (Split-Path $Env) | Out-Null
    $BaseArgs = @($Base | Select-Object -Skip 1)
    & $Base[0] @BaseArgs -m venv $Env
    if ($LASTEXITCODE -ne 0) { throw "Creating the Python environment failed." }
}

Write-Host "== Dependencies ==" -ForegroundColor DarkYellow
# offline: carry on with the packages already installed
& $Py -m pip install -r (Join-Path $AppDir "requirements.txt") --quiet --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { Write-Host "Could not update the dependencies (offline?): using the installed ones." -ForegroundColor Yellow }

if ($SkipTests) { Write-Host "Tests skipped." -ForegroundColor Yellow } else {
Write-Host "== Tests ==" -ForegroundColor DarkYellow
# the tests work in a folder of their own (never on your data); it is emptied at the end
$env:EPYS_DATA = Join-Path $env:TEMP "Epys-test"
Push-Location $AppDir
try {
    & $Py -m pytest -q -p no:cacheprovider tests
    if ($LASTEXITCODE -ne 0) { throw "Some tests fail: the executable was not rebuilt." }
    $Node = (Get-Command node -ErrorAction SilentlyContinue).Source
    $JsTests = Join-Path $AppDir "tests\ui.test.mjs"
    if ($Node -and (Test-Path $JsTests)) {
        Write-Host "== Interface tests (JavaScript) ==" -ForegroundColor DarkYellow
        & $Node $JsTests
        if ($LASTEXITCODE -ne 0) { throw "Some interface tests fail: the executable was not rebuilt." }
        Write-Host "JavaScript tests passed."
    } else { Write-Host "Node.js not found: interface tests skipped." -ForegroundColor Yellow }
} finally {
    Pop-Location
    Remove-Item $env:EPYS_DATA -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item Env:EPYS_DATA
}
}

if ($NoBuild) { Write-Host "== Tests passed ==" -ForegroundColor Green; exit 0 }

Write-Host "== Executable ==" -ForegroundColor DarkYellow
$BuildArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $AppDir "build_exe.ps1"))
if ($Staging) { $BuildArgs += "-Staging" }
if ($Fast) { $BuildArgs += "-Fast" }
& powershell @BuildArgs
if ($LASTEXITCODE -ne 0) { throw "Building the executable failed." }
if ($Staging) { Write-Host "== Ready ==" -ForegroundColor Green }
