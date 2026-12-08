# Copies your .env values and personal.yaml into this repo's GitHub Secrets, where the
# scheduled workflows read them. GitHub encrypts secrets and hides them in logs.
# Run it yourself from the project folder:  .\scripts\upload-secrets.ps1
# It prints only the NAMES it set, never the values. Re-run it after changing .env or
# personal.yaml. The work is done by upload_secrets.py (see there for why).

$python = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Python environment not found. Run the setup steps in README.md first." }
Push-Location (Join-Path $PSScriptRoot "..")
try {
  & $python (Join-Path $PSScriptRoot "upload_secrets.py")
} finally {
  Pop-Location
}
