# Jalankan dashboard Nexus untuk akses online via Cloudflare Tunnel (Rp0)
# Prasyarat: Python venv siap, Node deps siap, cloudflared terpasang.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# 1) Build frontend (sekali / saat ada perubahan UI)
if (-not (Test-Path "nexus-data-intelligence-live\dist\index.html")) {
  Write-Host "Build frontend..."
  Push-Location "nexus-data-intelligence-live"
  npm run build
  Pop-Location
} else {
  Write-Host "Build frontend sudah ada (skip). Hapus dist/ jika ingin build ulang."
}

# 2) Cek env penting
if (-not $env:NEXUS_ALLOWED_USER_IDS) {
  Write-Host "PERINGATAN: NEXUS_ALLOWED_USER_IDS belum diset. Akses publik butuh allowlist user Supabase." -ForegroundColor Yellow
}
if ($env:NEXUS_LOCAL_DEV_AUTH -eq "true") {
  Write-Host "PERINGATAN: NEXUS_LOCAL_DEV_AUTH=true. Matikan untuk akses publik." -ForegroundColor Yellow
}

# 3) Start backend (serve API + dashboard dist)
Write-Host "Menjalankan backend di http://127.0.0.1:8000 ..."
Write-Host "Setelah backend jalan, buka terminal lain dan jalankan:"
Write-Host "  cloudflared tunnel --url http://127.0.0.1:8000" -ForegroundColor Cyan
Write-Host ""
& ".\.venv\Scripts\python.exe" -m uvicorn api.app:app --host 127.0.0.1 --port 8000
