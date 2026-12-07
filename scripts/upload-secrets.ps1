# Copies your .env values and personal.yaml into this repo's GitHub Secrets, where the
# scheduled workflows read them. GitHub encrypts secrets and hides them in logs.
# Run it yourself from the project folder:  .\scripts\upload-secrets.ps1
# It prints only the NAMES it set, never the values. Re-run it after changing .env or
# personal.yaml.

$ErrorActionPreference = "Stop"
$gh = (Get-Command gh -ErrorAction SilentlyContinue).Source
if (-not $gh) { $gh = "C:\Program Files\GitHub CLI\gh.exe" }
if (-not (Test-Path $gh)) { throw "GitHub CLI (gh) not found. Install it: winget install GitHub.cli" }
if (-not (Test-Path ".env")) { throw "Run this from the project folder (where .env is)." }

$names = @(
  "ICLOUD_USER", "ICLOUD_APP_PASSWORD",
  "GMAIL_PERSONAL_USER", "GMAIL_PERSONAL_APP_PASSWORD",
  "GMAIL_SCHOOL_USER", "GMAIL_SCHOOL_APP_PASSWORD",
  "ANTHROPIC_API_KEY", "PUSHOVER_USER_KEY", "PUSHOVER_APP_TOKEN", "DIGEST_TO"
)

foreach ($line in Get-Content ".env") {
  if ($line -match '^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$') {
    $name = $Matches[1]
    $value = $Matches[2]
    if ($names -notcontains $name) { continue }
    if ($value -eq "") { Write-Host "skipped $name (empty in .env)"; continue }
    & $gh secret set $name --body $value | Out-Null
    Write-Host "set $name"
  }
}

if (Test-Path "personal.yaml") {
  $personal = Get-Content "personal.yaml" -Raw
  & $gh secret set PERSONAL_CONFIG --body $personal | Out-Null
  Write-Host "set PERSONAL_CONFIG (from personal.yaml)"
}

Write-Host ""
Write-Host "Done. The schedule is still OFF. To switch it on:"
Write-Host "  gh variable set SENTINEL_LIVE --body true"
Write-Host "To switch it off again:"
Write-Host "  gh variable set SENTINEL_LIVE --body false"
