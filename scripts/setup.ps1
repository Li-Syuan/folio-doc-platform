$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
function New-Secret { [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)) }
if (!(Test-Path .env)) {
    $adminPassword = New-Secret
    $readerPassword = New-Secret
    @(
        "DJANGO_SECRET_KEY=$(New-Secret)"
        "POSTGRES_PASSWORD=$(New-Secret)"
        "ORACLE_PASSWORD=$(New-Secret)"
        "ORACLE_APP_PASSWORD=$(New-Secret)"
        "ONLYOFFICE_JWT_SECRET=$(New-Secret)"
        "FOLIO_ADMIN_PASSWORD=$adminPassword"
        "FOLIO_READER_PASSWORD=$readerPassword"
        'AI_MODEL=qwen2.5:1.5b'
    ) | Set-Content -Encoding utf8 .env
    @("admin=$adminPassword", "reader=$readerPassword") | Set-Content -Encoding utf8 .credentials.local
}
if (!(Select-String -Path .env -Pattern '^ORACLE_APP_PASSWORD=' -Quiet)) {
    throw '既有 PostgreSQL 安裝請先依 docs/ORACLE-LAN.md 備份遷移；不要直接切換空資料庫。'
}
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw 'Docker Compose 啟動失敗' }
docker compose exec -T ollama ollama pull qwen2.5:1.5b
if ($LASTEXITCODE -ne 0) { throw 'AI 模型下載失敗，可稍後重試。' }
foreach ($serviceUrl in @('http://localhost:8000/login/', 'http://localhost:8082/healthcheck')) {
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try {
            $response = Invoke-WebRequest -Uri $serviceUrl -TimeoutSec 5
            if ($response.StatusCode -eq 200) { $ready = $true; break }
        } catch { }
        Start-Sleep -Seconds 5
    }
    if (!$ready) { throw "服務尚未就緒：$serviceUrl；請查看 docker compose logs" }
}
Write-Host 'Folio: http://localhost:8000 — 初始帳密請見 .credentials.local（請勿公開）'
