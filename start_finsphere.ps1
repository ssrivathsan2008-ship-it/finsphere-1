# FinSphere AI - Launcher Script
Write-Host "==============================================" -ForegroundColor Cyan
Write-Host "  FinSphere AI - PS-FIN-01 Intelligent Ecosystem" -ForegroundColor Cyan
Write-Host "==============================================" -ForegroundColor Cyan

$scriptPath = Split-Path -Parent $MyInvocation.MyCommand.Definition
Set-Location -Path $scriptPath

Write-Host "[1/2] Verifying Python and dependencies..." -ForegroundColor Yellow
python -m pip install -q -r requirements.txt

Write-Host "[2/2] Launching Streamlit Application..." -ForegroundColor Green
python -m streamlit run finsphere/app.py
