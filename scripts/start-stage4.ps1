param([int]$Port=8514, [string]$OdmLauncher=$env:REMOTE_IMAGE_ODM_LAUNCHER)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv/Scripts/python.exe'
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$root/src;$root"
$env:OMP_NUM_THREADS = '1'
$env:MKL_THREADING_LAYER = 'SEQUENTIAL'
$temp = Join-Path $root 'work/temp'
New-Item -ItemType Directory -Force -Path $temp | Out-Null
$env:TEMP = $env:TMP = $temp
if ($OdmLauncher) {
    $launcher = (Get-Item -LiteralPath $OdmLauncher).FullName
    $env:REMOTE_IMAGE_ODM_COMMAND = ConvertTo-Json -Compress -InputObject @($launcher,'--max-concurrency','6','--skip-3dmodel','--no-gpu')
    $version = Join-Path (Split-Path $launcher -Parent) 'VERSION'
    if (Test-Path $version) { $env:REMOTE_IMAGE_ODM_VERSION = (Get-Content $version -Raw).Trim() }
}
$base = "http://127.0.0.1:$Port"
if (-not (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)) {
    $server = Start-Process -FilePath $python -WorkingDirectory $root -WindowStyle Hidden -PassThru -ArgumentList @(
        '-X','utf8','-m','streamlit','run','app/main.py','--server.address','127.0.0.1',
        '--server.port',$Port,'--server.headless','true','--browser.gatherUsageStats','false'
    ) -RedirectStandardOutput "$root/work/stage4web.log" -RedirectStandardError "$root/work/stage4web.err"
    $server.Id | Set-Content "$root/work/stage4web.pid"
}
for ($i=0; $i -lt 30; $i++) {
    try {
        if ((Invoke-WebRequest "$base/_stcore/health" -UseBasicParsing -TimeoutSec 2).Content -eq 'ok') {
            Write-Output "$base/?stage=4"
            return
        }
    } catch {}
    Start-Sleep -Milliseconds 500
}
throw '网页未启动，请查看 work/stage4web.err 或检查端口占用。'
