#Requires -Version 5.1
<#
.SYNOPSIS
    Pre-ship verification gate. One pass/fail pipeline, fail-fast.

.DESCRIPTION
    Stages:
      1. byte-compile      - every .py under app/ src/ tests/ parses
      2. pytest            - the unit suite (invented fixtures only), bracketed by the runtime
                             write probe (fleet_ratchets.runtime_write_ratchet --snapshot
                             before, --probe after): any untracked or ignored file the
                             tests left under a code folder fails; the run is recorded in
                             the machine-local unit ledger (scripts/unit_ledger.py)
     2b. test value        - fleet_ratchets.test_value_ratchet reads that run and fails when
                             a test module new in the diff shows no value (the
                             new-test-value rule alone); exit 3 ("not confirmed") is a
                             failure
         e2e               - tests/e2e in Chromium (desktop) and WebKit (iPhone) on four
                             pytest-xdist workers, each against its own disposable app
                             booted on a free port over an invented tree; a boot failure
                             fails, never skips
      3. structure ratchet - fleet_ratchets.structure_ratchet: file size, function
                             length, flat directories, the src -> app layer
                             contract and the root layout against the baseline;
                             an exit 3 ("not confirmed") is a failure, never a pass
                             (docs/layout.md)
      4. instruction ratchet - fleet_ratchets.instruction_ratchet: the prompt-audit lint
                             rules and size caps over CLAUDE.md / AGENTS.md /
                             skills against the baseline; exit 3 is a failure
      5. doc refs ratchet    - fleet_ratchets.doc_refs_ratchet: README.md / CLAUDE.md / docs
                             naming a path, module, link or port that does not exist,
                             against the baseline; exit 3 is a failure
      6. dead code ratchet   - fleet_ratchets.dead_code_ratchet: Python functions, classes and
                             methods nothing refers to, against the baseline;
                             an exit 3 is a failure
      7. static ratchet      - fleet_ratchets.static_ratchet: duplicated blocks (jscpd, needs
                             Node), unused imports/variables and likely-bug/security
                             patterns (ruff) against the baseline; exit 3 is a failure
      8. docs ratchet        - fleet_ratchets.docs_ratchet: README.md size and the history
                             markers (issue references, dated and changelog headings) in
                             README.md / docs against the baseline; exit 3 is a failure
      9. readme index ratchet - scripts/dev/readme_index_ratchet.py (repo-specific, not
                             vendored): every README.md top-level feature bullet's word
                             count against the baseline -- a bullet may not regrow into a
                             reference paragraph, and a brand-new bullet must fit the index
                             rule on its own; exit 3 is a failure
     10. comment ratchet     - fleet_ratchets.comment_ratchet: issue references in product-code
                             comments (Python, JS, CSS, PowerShell) against the baseline;
                             an exit 3 is a failure
     11. conventions ratchet - fleet_ratchets.conventions_ratchet: the no-window,
                             logging-not-print, no-drive-path, secret-compare,
                             git-wrapper and password-input-vendored rules against the
                             baseline; exit 3 is a failure
     12. runtime write ratchet - fleet_ratchets.runtime_write_ratchet: a write target resolving
                             under a code folder against the baseline; a new unresolvable
                             target is exit 3, a failure
     13. usage track ratchet - fleet_ratchets.usage_track_ratchet: a web control with no constant
                             tracking id, a <dialog> with no data-track-view, a built id or
                             an unwired usage log against the baseline; exit 3 is a failure
     14. UX surface ratchet  - fleet_ratchets.ux_surface_ratchet: a surface root with no constant
                             data-surface id, an id with no entry in docs/ux-surfaces.yaml, an
                             entry no element carries, an id on two surfaces or a link to an id
                             with no entry, against the baseline; also a map that does not
                             render and a change that commits the generated
                             docs/ux-surface-map.md; exit 3 is a failure
     15. request budget ratchet - fleet_ratchets.request_budget_ratchet: a fixed-rate browser poll
                             that reaches the server, a poll under 2 s, an undeclared fast server
                             loop, a directory walk in a request handler, a submit to the shared
                             default pool or a web app without the request-timing middleware,
                             against the baseline; exit 3 is a failure
     16. install standard ratchet - fleet_ratchets.install_standard_ratchet: an installer module
                             missing, undeclared or behind the scaffold's, an [install.migrate]
                             that does not parse, or docs/install.md without its Install, Update
                             or Migrate section, against the baseline; exit 3 is a failure
     17. personal data ratchet - fleet_ratchets.personal_data_ratchet: a local user path, an
                             email address, the owner's handle or a word from the
                             machine-local term list in a tracked file, against the
                             baseline; no term list to read is exit 3, a failure
     18. port host ratchet   - fleet_ratchets.port_host_ratchet: a port or host literal in a
                             script or code file outside the config resolver, against the
                             baseline; exit 3 is a failure
     19. clean tree ratchet  - fleet_ratchets.clean_tree_ratchet: a path the start smoke (a
                             throwaway app over invented trees) leaves changed in
                             `git status`, against the baseline; exit 3 is a failure

    Verdict line: the last line on stdout is `GATE-RESULT: PASS` or
    `GATE-RESULT: FAIL`, on every path that can still run code. Never pipe the
    gate when its exit code matters (a pipeline reports its last command's
    status, so `... | tail -40` turns a red run green); a caller that cannot
    avoid a pipe asserts on that line. A run with no such line is not a pass.

    Anchors to the repo root, so run it from anywhere:
        powershell -File scripts/verify-before-ship.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

# gate-verdict:begin
# The verdict is the last stdout line of every path that can still run code. A
# terminating error under the "Stop" preference above would otherwise print to
# stderr only and exit 1, leaving a piped caller an empty, apparently clean run,
# so the trap reports it on stdout first. Exit codes stay 0 (pass) and 1 (fail).
function Write-GateResult($verdict) {
    Write-Host "GATE-RESULT: $verdict"
}

function Complete-Gate([int]$Code) {
    Write-GateResult $(if ($Code -eq 0) { "PASS" } else { "FAIL" })
    exit $Code
}

trap {
    Write-Host ""
    Write-Host "[FAIL] the gate aborted on an unhandled error:" -ForegroundColor Red
    Write-Host ("       {0}" -f $_.Exception.Message) -ForegroundColor Red
    Complete-Gate 1
}

function Invoke-Stage {
    param([string]$Name, [scriptblock]$Body)
    Write-Host ""
    Write-Host ">> $Name" -ForegroundColor Cyan
    & $Body
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[FAIL] $Name (exit $LASTEXITCODE)" -ForegroundColor Red
        Complete-Gate 1
    }
    Write-Host "[PASS] $Name" -ForegroundColor Green
}
# gate-verdict:end

Set-Location (Join-Path $PSScriptRoot "..")

$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "[FAIL] .venv not found at $py" -ForegroundColor Red
    Write-Host "       Create it and run: $py -m pip install -r requirements-dev.txt" -ForegroundColor Red
    Complete-Gate 1
}

# Box load lock: re-runs this script under the shared lock and exits with its
# code. The gate itself only ever exits 0 or 1, so the helper's exit 3 ("lock
# not taken in time") cannot be confused with it. Loaded as text, not dot-sourced
# from its file: under an AllSigned policy a dot-sourced unsigned file is refused,
# while a ScriptBlock made from its text runs with the policy unchanged.
. ([scriptblock]::Create([IO.File]::ReadAllText((Join-Path $PSScriptRoot "box_lock_gate.ps1")))); Enter-BoxLockGate

Invoke-Stage "byte-compile"      { & $py -m compileall -q app src tests }
# Runtime write probe, first half: what already sits untracked or ignored under
# the code folders, so the probe after the tests names only what they wrote.
$runtimeSnapshot = Join-Path ([IO.Path]::GetTempPath()) "runtime-write-snapshot-$PID.json"
Invoke-Stage "runtime write probe (snapshot)" { & $py -m fleet_ratchets.runtime_write_ratchet --snapshot $runtimeSnapshot }
# The unit run is recorded in the run ledger, which the test value ratchet reads right after. The
# ledger is this machine's history, shared by every worktree, so it sits outside the tree.
$tvState = & $py -c "from src.runtime_data import runtime_data_dir; print(runtime_data_dir('folder-explorer') / 'test-value')"
if ($LASTEXITCODE -ne 0 -or -not $tvState) {
    Write-Host "[FAIL] the test value state folder could not be resolved (src.runtime_data)" -ForegroundColor Red
    Complete-Gate 1
}
$tvLedger = Join-Path $tvState "gate-unit-ledger.jsonl"
$tvMap = Join-Path $tvState "test-value-coverage-map.json"
$tvRun = [guid]::NewGuid().ToString("N")
Invoke-Stage "pytest"            { & $py "scripts/unit_ledger.py" run --ledger $tvLedger --label gate --run-id $tvRun -- $py -m pytest -q -p scripts.unit_ledger_pytest tests --ignore=tests/e2e }
Invoke-Stage "test value ratchet" { & $py -m fleet_ratchets.test_value_ratchet --rules new-test-value --ledger $tvLedger --run-id $tvRun --coverage-map $tvMap --probe-dir "scripts/spawn_probe" }
$env:FOLDER_EXPLORER_E2E_AUTOBOOT = "1"
# Four workers, a fixed count so the load is the same on any box: each boots its own app and
# browser context, and more workers add loopback sockets (tests/e2e/_port_pool.py).
# The per-test seconds /e2e-audit reads (.fleet.toml [e2e] progress_log): each browser run is
# appended to the primary checkout's log, since a linked worktree goes when its issue ships.
$commonDir = & git rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -eq 0 -and $commonDir) {
    $env:FOLDER_EXPLORER_E2E_PROGRESS_LOG = Join-Path (Split-Path -Parent $commonDir) "webapp\e2e-progress.log"
} else {
    Write-Host "[NOT RECORDED] e2e timing - git did not name the primary checkout" -ForegroundColor Yellow
}
Invoke-Stage "e2e"               { & $py -m pytest -q tests/e2e -n 4 -p tests.e2e._progress_log }
Remove-Item Env:\FOLDER_EXPLORER_E2E_PROGRESS_LOG -ErrorAction SilentlyContinue
# The Mac nightly runs the request-budget tests on WebKit. 0 passes; 4 (WebKit not
# installed) and 5 (no budget test) are "not run", printed as such and never as a
# pass; anything else, 3 (not confirmed) included, fails the gate.
Write-Host ""
Write-Host ">> request budget on webkit" -ForegroundColor Cyan
& $py "scripts/tools/webkit_budget_check.py"
$webkitBudget = $LASTEXITCODE
if ($webkitBudget -eq 0) {
    Write-Host "[PASS] request budget on webkit" -ForegroundColor Green
} elseif ($webkitBudget -eq 4) {
    Write-Host "[NOT RUN] request budget on webkit - WebKit is not installed here, so the nightly's engine was not checked" -ForegroundColor Yellow
} elseif ($webkitBudget -eq 5) {
    Write-Host "[NOT RUN] request budget on webkit - no request-budget test in this repo" -ForegroundColor Yellow
} else {
    Write-Host "[FAIL] request budget on webkit (exit $webkitBudget)" -ForegroundColor Red
    Complete-Gate 1
}
Invoke-Stage "runtime write probe" { & $py -m fleet_ratchets.runtime_write_ratchet --probe $runtimeSnapshot }
Invoke-Stage "structure ratchet" { & $py -m fleet_ratchets.structure_ratchet }
Invoke-Stage "instruction ratchet" { & $py -m fleet_ratchets.instruction_ratchet }
Invoke-Stage "doc refs ratchet" { & $py -m fleet_ratchets.doc_refs_ratchet }
Invoke-Stage "dead code ratchet" { & $py -m fleet_ratchets.dead_code_ratchet }
Invoke-Stage "static ratchet" { & $py -m fleet_ratchets.static_ratchet }
Invoke-Stage "docs ratchet" { & $py -m fleet_ratchets.docs_ratchet }
Invoke-Stage "readme index ratchet" { & $py "scripts/dev/readme_index_ratchet.py" }
Invoke-Stage "comment ratchet" { & $py -m fleet_ratchets.comment_ratchet }
Invoke-Stage "conventions ratchet" { & $py -m fleet_ratchets.conventions_ratchet }
Invoke-Stage "runtime write ratchet" { & $py -m fleet_ratchets.runtime_write_ratchet }
Invoke-Stage "usage track ratchet" { & $py -m fleet_ratchets.usage_track_ratchet }
Invoke-Stage "ux surface ratchet" { & $py -m fleet_ratchets.ux_surface_ratchet }
# Design lint: a new design-system contract finding, or a vendored UI file edited here, fails the ship; exit 3 (not confirmed) fails too.
Invoke-Stage "design lint ratchet" { & $py -m fleet_ratchets.design_lint_ratchet }
Invoke-Stage "request budget ratchet" { & $py -m fleet_ratchets.request_budget_ratchet }
Invoke-Stage "install standard ratchet" { & $py -m fleet_ratchets.install_standard_ratchet }
Invoke-Stage "glossary ratchet" { & $py -m fleet_ratchets.glossary_ratchet }
Invoke-Stage "personal data ratchet" { & $py -m fleet_ratchets.personal_data_ratchet }
Invoke-Stage "port host ratchet" { & $py -m fleet_ratchets.port_host_ratchet }
Invoke-Stage "clean tree ratchet" { & $py -m fleet_ratchets.clean_tree_ratchet }
Invoke-Stage "security ratchet" { & $py -m fleet_ratchets.security_ratchet }

Write-Host ""
Write-Host "[PASS] all checks green - safe to ship." -ForegroundColor Green
Complete-Gate 0
