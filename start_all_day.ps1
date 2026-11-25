# One-click launcher for AVTARA Backend + Cloudflare Tunnel (+ local Attendee if Docker Desktop is running)
$ErrorActionPreference = "Continue"

Write-Host "Checking Docker Desktop for local Attendee..."
docker info *> $null
if ($LASTEXITCODE -eq 0) {
    Write-Host "Starting local Attendee containers on port 8001..."
    Push-Location "c:\Users\parid\claim\attendee"
    docker compose -f dev.docker-compose.yaml up -d
    Pop-Location
} else {
    Write-Host "Docker Desktop is not running — skipping local Attendee (start Docker Desktop first if using local bot)." -ForegroundColor Yellow
}

Write-Host "Starting AVTARA Backend on http://0.0.0.0:8000 ..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location c:\Users\parid\claim\AVTARA\backend; c:\Users\parid\claim\ai-employee\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000"

Write-Host "Starting Cloudflare Tunnel for port 8000 ..."
Start-Process powershell -ArgumentList "-NoExit", "-Command", "& 'C:\Program Files (x86)\cloudflared\cloudflared.exe' tunnel --url http://localhost:8000"

Write-Host "Done! Note: if cloudflared prints a new trycloudflare.com URL, update PUBLIC_BASE_URL in .env.staging and Settings -> Backend URL." -ForegroundColor Cyan
