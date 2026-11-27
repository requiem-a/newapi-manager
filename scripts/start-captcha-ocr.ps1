param(
    [string]$Python = 'python',
    [int]$Port = 8017,
    [string]$RuntimeDirectory = (Join-Path $env:LOCALAPPDATA 'api-manager/captcha-ocr')
)

$ErrorActionPreference = 'Stop'
$ocrRepo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtime = [IO.Path]::GetFullPath($RuntimeDirectory)
$venv = Join-Path $ocrRepo '.venv-ocr'
$workerPython = Join-Path $venv 'Scripts/python.exe'
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
$pidFile = Join-Path $runtime 'process-id.txt'
if (Test-Path -LiteralPath $pidFile) {
    $existing = Get-Process -Id ([int](Get-Content -LiteralPath $pidFile)) -ErrorAction SilentlyContinue
    if ($existing -and $existing.Path -eq $workerPython) {
        Write-Output "OCR is already running (PID $($existing.Id)). Environment file: $(Join-Path $runtime 'ocr.env')"
        exit 0
    }
}
if (-not (Test-Path -LiteralPath $workerPython)) {
    & $Python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create OCR virtual environment' }
}
& $workerPython -m pip install --disable-pip-version-check -r (Join-Path $ocrRepo 'ocr-service/requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Failed to install OCR dependencies' }
$tokenFile = Join-Path $runtime 'service-token.txt'
if (-not (Test-Path -LiteralPath $tokenFile)) {
    $bytes = New-Object byte[] 32
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) } finally { $generator.Dispose() }
    ([BitConverter]::ToString($bytes)).Replace('-', '').ToLowerInvariant() | Set-Content -LiteralPath $tokenFile -NoNewline
}
$workerToken = (Get-Content -LiteralPath $tokenFile -Raw).Trim()
@("CAPTCHA_OCR_URL=http://127.0.0.1:$Port", "CAPTCHA_OCR_TOKEN=$workerToken") | Set-Content -LiteralPath (Join-Path $runtime 'ocr.env') -Encoding utf8
$previousToken = $env:CAPTCHA_OCR_TOKEN
try {
    $env:CAPTCHA_OCR_TOKEN = $workerToken
    $scriptPath = Join-Path $ocrRepo 'ocr-service/service.py'
    $worker = Start-Process -FilePath $workerPython -ArgumentList @('"' + $scriptPath + '"', '--port', $Port) -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtime 'stdout.log') -RedirectStandardError (Join-Path $runtime 'stderr.log') -PassThru
    $worker.Id | Set-Content -LiteralPath $pidFile
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        if ($worker.HasExited) { throw "OCR exited. See $(Join-Path $runtime 'stderr.log')" }
        try {
            $health = Invoke-RestMethod "http://127.0.0.1:$Port/health" -Headers @{ Authorization = "Bearer $workerToken" } -TimeoutSec 1
            if ($health.ready) {
                Write-Output "OCR ready at http://127.0.0.1:$Port (PID $($worker.Id))."
                Write-Output "Load $(Join-Path $runtime 'ocr.env') into the Go manager process. For Docker use host.docker.internal instead of 127.0.0.1."
                exit 0
            }
        } catch { }
        Start-Sleep -Milliseconds 250
    }
    Stop-Process -Id $worker.Id
    throw 'OCR did not become ready; stopped the new worker'
} finally {
    $env:CAPTCHA_OCR_TOKEN = $previousToken
}
