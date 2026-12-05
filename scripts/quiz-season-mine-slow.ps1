# Slow, low-resource quiz mining for the in-season editions on the owner PC (owner 2026-12-05: "just continue adding more,
# a loop like mining, low resource, slow, in background" - Christmas: winter / kpop_xmas / jpop_xmas emoji + trivia and the
# K-pop Christmas idol photos).
#   * every cycle: core/quiz/quiz_pool_grow.py mine (QUIZ_MINE_SEASON_ONLY=1, cats emoji,trivia,kpop_xmas_idol, a short budget)
#     -> publish: the candidates are STAGED on the release edit-pools-staging like the nightly GitHub mining; nothing goes live
#     before the session review (pull-staged / import-staged / push-manifests)
#   * Idle priority (inherited by python / node), 2 threads, one cycle every -EveryMin minutes
#   * never between 02:00 and 08:00 UTC (the nightly GitHub / Kaggle mining shares quiz-grow-state.json on the release)
#   * waits while output/quiz-season-mine/PAUSE exists, stops when output/quiz-season-mine/STOP exists
#   start:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\quiz-season-mine-slow.ps1
param(
  [int]$EveryMin = 180,
  [int]$BudgetMin = 25,
  [string]$Cats = 'emoji,trivia,kpop_xmas_idol,kpop_song'
)
(Get-Process -Id $PID).PriorityClass = 'Idle'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Py = Join-Path $env:LOCALAPPDATA 'Temp\acapvenv\Scripts\python.exe'
$Work = Join-Path $Root 'output\quiz-season-mine'
New-Item -ItemType Directory -Force $Work | Out-Null
$Log = Join-Path $Work 'loop.log'
function Say($m) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Out-File -Append -Encoding utf8 $Log }

# the LLM keys from .env (never printed or logged)
Get-Content (Join-Path $Root '.env') -ErrorAction SilentlyContinue | ForEach-Object {
  if ($_ -match '^\s*((GEMINI|OPENROUTER)_API_KEY(_\d+)?)\s*=\s*"?([^"#\s]+)') { Set-Item -Path "Env:$($Matches[1])" -Value $Matches[4] }
}
$env:PYTHONIOENCODING = 'utf-8'
$env:QUIZ_MINE_SEASON_ONLY = '1'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '2'
$env:POP_THREADS = '2'

Say "season loop started (pid $PID, Idle priority, every $EveryMin min, budget $BudgetMin min, cats $Cats)"
$k = 0
while ($true) {
  if (Test-Path (Join-Path $Work 'STOP')) { Say 'STOP file: exiting'; break }
  if (Test-Path (Join-Path $Work 'PAUSE')) { Start-Sleep -Seconds 300; continue }
  $h = (Get-Date).ToUniversalTime().Hour
  if ($h -ge 2 -and $h -lt 8) { Start-Sleep -Seconds 900; continue }
  $k++
  $cyc = Join-Path $Work ("c{0}-{1}" -f (Get-Date -Format 'yyyyMMdd-HHmm'), $k)
  $st = Join-Path $cyc 'st'
  New-Item -ItemType Directory -Force $st | Out-Null
  try {
    $env:GH_TOKEN = (& gh auth token --user drcompilationyt7-alt 2>$null)
    & gh release download edit-pools-staging --pattern quiz-grow-state.json --dir $st --clobber 2>$null
    if (-not (Test-Path (Join-Path $st 'quiz-grow-state.json'))) { '{}' | Out-File -Encoding ascii (Join-Path $st 'quiz-grow-state.json') }
    $mine = (& $Py core/quiz/quiz_pool_grow.py mine --shard light --cats $Cats --work $cyc --state (Join-Path $st 'quiz-grow-state.json') --budget-min $BudgetMin 2>&1 | Select-Object -Last 3) -join ' | '
    if (Test-Path (Join-Path $cyc 'out\candidates.json')) {
      $pub = (& $Py core/quiz/quiz_pool_grow.py publish --artifacts $cyc --out (Join-Path $cyc 'staged') --state (Join-Path $st 'quiz-grow-state.json') 2>&1 | Select-Object -Last 1) -join ' '
      Say ("cycle {0}: staged {1}" -f $k, $pub.Substring(0, [Math]::Min(400, $pub.Length)))
    } else {
      Say ("cycle {0}: nothing mined ({1})" -f $k, $mine.Substring(0, [Math]::Min(300, $mine.Length)))
    }
  } catch { Say "cycle $k error: $($_.Exception.Message)" }
  finally { Remove-Item Env:GH_TOKEN -ErrorAction SilentlyContinue }
  # keep only the last 3 cycle folders (the candidates live on the release)
  Get-ChildItem $Work -Directory | Where-Object { $_.Name -like 'c2*' } | Sort-Object Name | Select-Object -SkipLast 3 | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
  for ($i = 0; $i -lt $EveryMin; $i++) {
    if (Test-Path (Join-Path $Work 'STOP')) { break }
    Start-Sleep -Seconds 60
  }
}
