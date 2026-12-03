<#
.SYNOPSIS
  Tests SPADRA from the PowerShell prompt: environment, TypeScript, build, Python, browser tests, and the latest Modeller updates.

.DESCRIPTION
  Runs every step even when one fails, then prints a table (step, result, time) and a short list of things to look at by hand.
  Exit code 0 only when every step passed.

.PARAMETER Slai     The SLAI folder (default G:\GAIA\AI\SLAI).
.PARAMETER Quick    Only the checks for the latest updates (skips the full Python suite and the full browser suite).
.PARAMETER SkipE2E  Skip all browser tests (they need Playwright's Chromium: npx playwright install chromium).
.PARAMETER Start    Start SPADRA when the tests are done, so you can try the updates by hand.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File G:\GAIA\AI\SLAI\applications\SPADRA\test_spadra.ps1
  powershell -ExecutionPolicy Bypass -File G:\GAIA\AI\SLAI\applications\SPADRA\test_spadra.ps1 -Quick -Start
#>
[CmdletBinding()]
param(
  [string]$Slai = "G:\GAIA\AI\SLAI",
  [switch]$Quick,
  [switch]$SkipE2E,
  [switch]$Start
)

$ErrorActionPreference = "Continue"
$Spadra  = Join-Path $Slai "applications\SPADRA"
$Results = New-Object System.Collections.ArrayList
$Total   = [System.Diagnostics.Stopwatch]::StartNew()

function Step {
  param([string]$Name, [scriptblock]$Body, [string]$Where)
  Write-Host ""
  Write-Host ("=== " + $Name) -ForegroundColor Cyan
  Push-Location $Where
  $global:LASTEXITCODE = 0
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $ok = $true
  try {
    & $Body
    if ($LASTEXITCODE -ne 0) { $ok = $false }
  } catch {
    Write-Host ("  error: " + $_.Exception.Message) -ForegroundColor Red
    $ok = $false
  }
  $sw.Stop()
  Pop-Location
  $colour = "Green"; $word = "PASS"
  if (-not $ok) { $colour = "Red"; $word = "FAIL" }
  Write-Host ("--- " + $word + "  " + $Name + "  (" + [int]$sw.Elapsed.TotalSeconds + " s)") -ForegroundColor $colour
  [void]$Results.Add([pscustomobject]@{ Step = $Name; Result = $word; Seconds = [int]$sw.Elapsed.TotalSeconds })
}

function Skip {
  param([string]$Name, [string]$Why)
  Write-Host ""
  Write-Host ("=== " + $Name + "  (skipped: " + $Why + ")") -ForegroundColor DarkGray
  [void]$Results.Add([pscustomobject]@{ Step = $Name; Result = "SKIP"; Seconds = 0 })
}

# ---------------------------------------------------------------------------------------------------------------- setup
if (-not (Test-Path $Spadra)) { Write-Host ("Cannot find " + $Spadra + ". Pass -Slai <folder>.") -ForegroundColor Red; exit 2 }

$activate = Join-Path $Slai "venv\Scripts\Activate.ps1"
if (Test-Path $activate) { . $activate; Write-Host ("Using the virtual environment " + (Join-Path $Slai "venv")) -ForegroundColor DarkGray }
else { Write-Host "No venv folder found: using the python on PATH." -ForegroundColor Yellow }
$env:PYTHON = (Get-Command python).Source          # the browser tests start the server with this python
$env:PYTHONPATH = $Slai

Step "Tools and branch" {
  python --version
  node --version
  npm --version
  git -C $Slai rev-parse --abbrev-ref HEAD
  git -C $Slai status --short applications/SPADRA | Measure-Object | ForEach-Object { Write-Host ("  changed files under SPADRA: " + $_.Count) }
  $global:LASTEXITCODE = 0
} $Spadra

if (-not (Test-Path (Join-Path $Spadra "node_modules"))) {
  Step "npm install (node_modules missing)" { npm install } $Spadra
}

# ---------------------------------------------------------------------------------------------------------------- environment, types, build
Step "TypeScript type check" { npm run typecheck } $Spadra

# the TypeScript tests for the interactive-modelling work and the material colours
$modellerTs = @(Get-ChildItem (Join-Path $Spadra "tests_ts") -Filter "modeller_*.test.ts" | ForEach-Object { "tests_ts/" + $_.Name })
Step ("TypeScript tests: Modeller updates (" + $modellerTs.Count + " files)") { npx tsx --test @modellerTs } $Spadra

if ($Quick) { Skip "TypeScript tests: everything" "-Quick" }
else        { Step "TypeScript tests: everything" { npm test } $Spadra }

# the browser tests and the app serve dist/, which is stale until it is built
Step "Build the web client (npm run build)" { npm run build } $Spadra
# --check needs the built client (dist/), so it runs after the build
Step "SPADRA --check (can this installation run it? needs the build)" { python -m applications.SPADRA --check } $Slai

# ---------------------------------------------------------------------------------------------------------------- Python
$updates = @(
  "applications.SPADRA.tests.test_modeller_creation",
  "applications.SPADRA.tests.test_modeller_array_stacking",
  "applications.SPADRA.tests.test_modeller_validate_units",
  "applications.SPADRA.tests.test_modeller_materials",
  "applications.SPADRA.tests.test_modeller_sunflower",
  "applications.SPADRA.tests.test_modeller_api"
)
Step "Python tests: Modeller updates (creation frame, stacked arrays, units, materials, sunflower, API)" { python -m unittest @updates } $Slai
Step "Python tests: all Modeller tests" { python -m unittest discover -s applications/SPADRA/tests -p "test_modeller*.py" -t . } $Slai

if ($Quick) { Skip "Python tests: whole SPADRA suite" "-Quick" }
else        { Step "Python tests: whole SPADRA suite" { npm run test:py } $Spadra }

# the sunflower: build it, save it, reopen it from disk and check what the report claims
$check = Join-Path $env:TEMP "spadra_sunflower_check.py"
$sgeo  = Join-Path $env:TEMP "spadra_sunflower_check.sgeo"
@'
import sys
from applications.SPADRA.modeller import sgeo_io
from applications.SPADRA.modeller.examples import sunflower as SF

path = sys.argv[1]
bad = []
for h in (500.0, 1000.0, 2000.0):
    S = SF.build(h)
    top = SF.height_of(S)
    print("Height %6.0f mm -> top %.4f mm, %d petals, stem diameter %.1f mm" % (h, top, 2 * int(next(p["value"] for p in S.run("params", {})["result"]["parameters"] if p["name"] == "PetalsPerRow")), 2 * h / 45))
    if abs(top - h) > h * 1e-4:
        bad.append("height at %g is %g" % (h, top))
    for bid, b in S.model.d["bodies"].items():
        rep = S.state.reports[bid]
        if rep["class"] != "closed_solid" or rep["self_intersections"] != 0:
            bad.append("%s at %g: %s, self-intersections %s" % (b["name"], h, rep["class"], rep["self_intersections"]))
S = SF.build(1000.0)
floating = [r for r in SF.attachment_report(S) if not r["attached"]]
print("floating pieces at 1000 mm:", len(floating))
if floating:
    bad.append("%d floating pieces" % len(floating))
sgeo_io.save(S, path, overwrite=True)
S2, info = sgeo_io.open_file(path)
print("reopened:", info["kind"], "warnings:", info["warnings"], "height:", round(SF.height_of(S2), 3))
if info["kind"] != "modeller" or abs(SF.height_of(S2) - 1000.0) > 0.1:
    bad.append("the saved file does not reopen as the same sunflower")
colours = {o["material"]: o["colour"] for o in S2.run("scene", {})["result"]["objects"] if o["material"]}
print("material colours:", colours)
if len(colours) != 5:
    bad.append("expected 5 material colours, found %d" % len(colours))
S2.run("set_param", {"key": "Height", "value": 1500.0})
print("Height 1500 ->", round(SF.height_of(S2), 3))
if abs(SF.height_of(S2) - 1500.0) > 0.2:
    bad.append("changing Height to 1500 gives %g" % SF.height_of(S2))
for line in bad:
    print("PROBLEM:", line)
sys.exit(1 if bad else 0)
'@ | Set-Content -Path $check -Encoding UTF8
Step "Sunflower: build at 0.5, 1 and 2 m, save .sgeo, reopen, colours, Height change" { python $check $sgeo } $Slai

# ---------------------------------------------------------------------------------------------------------------- browser
if ($SkipE2E) {
  Skip "Browser tests" "-SkipE2E"
} else {
  Step "Browser test: Modeller window (real server, real browser)" { node --test --test-concurrency=1 tests_e2e/modeller_window.e2e.test.mjs } $Spadra
  if ($Quick) { Skip "Browser tests: everything" "-Quick" }
  else        { Step "Browser tests: everything (npm run test:e2e)" { npm run test:e2e } $Spadra }
}

# ---------------------------------------------------------------------------------------------------------------- report
$Total.Stop()
Write-Host ""
Write-Host "=================== SUMMARY ===================" -ForegroundColor Cyan
$Results | Format-Table -AutoSize | Out-String | Write-Host
$failed = @($Results | Where-Object { $_.Result -eq "FAIL" })
Write-Host ("Total " + [int]$Total.Elapsed.TotalMinutes + " min " + $Total.Elapsed.Seconds + " s") -ForegroundColor DarkGray

Write-Host ""
Write-Host "To check by hand in the app (nothing here can see the screen):" -ForegroundColor Yellow
@(
  "Modeller > New model > Sunflower: builds in about 15 s; yellow petals, dark brown disc, green stem, leaves and sepals in Colored display mode.",
  "Sunflower: set Height to 500 and 2000 in the parameters: thicker stem and more petals when taller, top always at Height, no part floating.",
  "Open G:\GAIA\AI\SLAI\applications\SPADRA\modeller\examples\sunflower.sgeo (File > Open).",
  "Creation: pick a shape and draw it where the cursor is on the construction plane; the shape lands on the plane you point at.",
  "Modifier icons in the Modify menu and the stack; View cube and the Top/Front/Right/Perspective/Orthographic views; grid bar controls.",
  "Display modes (Wireframe, Lined, Colored, Gray ...) and Object / Vertex / Edge / Face selection, including region select.",
  "Metres and feet: New model with unit m or ft, then New > Sunflower (used to fail the validity check).",
  "Undo and redo after define_material / set material."
) | ForEach-Object { Write-Host ("  [ ] " + $_) }

if ($Start) {
  Write-Host ""
  Write-Host "Starting SPADRA (Ctrl+C to stop) ..." -ForegroundColor Cyan
  Set-Location $Slai
  python -m applications.SPADRA
}

if ($failed.Count -gt 0) { Write-Host ("`n" + $failed.Count + " step(s) failed.") -ForegroundColor Red; exit 1 }
Write-Host "`nAll steps passed." -ForegroundColor Green
exit 0
