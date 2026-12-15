# start.ps1 - start NoctOwo from the virtual environment.
# Usage: .\start.ps1 [-Entry bootstrap.py]
# The default entry is bootstrap.py. It starts the site and the bot in one
# process. The site serves /welcome when a token or channel is missing.
# Pass main.py or praybot.py to run one of the other entry points.
param(
    [string]$Entry = "bootstrap.py",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Extra
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    throw ".venv is missing. Run .\install.ps1 first."
}

$EntryPath = Join-Path $Root $Entry
if (-not (Test-Path -LiteralPath $EntryPath)) {
    throw "no such entry point: $Entry. Use bootstrap.py, main.py or praybot.py."
}

& $Python $EntryPath @Extra
exit $LASTEXITCODE
