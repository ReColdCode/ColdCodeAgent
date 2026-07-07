Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location (Join-Path $root "backend")

uv sync
uv run uvicorn app.main:app --reload --reload-dir app --host 127.0.0.1 --port 18787
