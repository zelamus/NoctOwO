# install.ps1 - set up NoctOwo on Windows with PowerShell 5.1 or newer.
#
# The script is idempotent: an existing .venv and an existing .env are kept.
# It never writes a token. The default action starts the site, where the owner
# enters the values.
param(
    [string]$Dir = "",
    [switch]$NoSetup,
    [switch]$TerminalSetup
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($NoSetup -and $TerminalSetup) {
    throw "-NoSetup and -TerminalSetup cannot be used together."
}

$Root = if ($Dir) { $Dir } else { $PSScriptRoot }
if (-not (Test-Path -LiteralPath $Root)) {
    # Create the folder when the folder does not exist.
    New-Item -ItemType Directory -Path $Root -Force | Out-Null
}
$Root = (Resolve-Path -LiteralPath $Root).Path
if (-not (Test-Path -LiteralPath (Join-Path $Root "requirements.txt"))) {
    throw "requirements.txt is missing in $Root. Point -Dir at a clone of NoctOwo."
}
Set-Location -LiteralPath $Root
Write-Host "Folder: $Root"

function Invoke-Python {
    param(
        [string]$Python,
        [string[]]$Arguments
    )
    & $Python @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "command failed with exit code $LASTEXITCODE : $Python $($Arguments -join ' ')"
    }
}

function Find-Python {
    $Candidates = @()
    $PyCommand = Get-Command py -ErrorAction SilentlyContinue
    if ($PyCommand) {
        foreach ($Prefix in @("-3.13", "-3.12", "-3.11", "-3")) {
            $Candidates += @{ Exe = $PyCommand.Source; Prefix = @($Prefix) }
        }
    }
    foreach ($Name in @("python", "python3")) {
        $Command = Get-Command $Name -ErrorAction SilentlyContinue
        if ($Command) {
            $Candidates += @{ Exe = $Command.Source; Prefix = @() }
        }
    }
    foreach ($Candidate in $Candidates) {
        $PreviousPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $VersionText = (& $Candidate.Exe @($Candidate.Prefix) --version 2>&1 | Out-String).Trim()
            $VersionOk = $LASTEXITCODE -eq 0
            $CheckOk = $false
            if ($VersionOk) {
                & $Candidate.Exe @($Candidate.Prefix) -c "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 11) else 1)"
                $CheckOk = $LASTEXITCODE -eq 0
            }
        } finally {
            $ErrorActionPreference = $PreviousPreference
        }
        if (-not $VersionOk) { continue }
        $Match = [regex]::Match($VersionText, "Python\s+(\d+)\.(\d+)")
        if (-not $Match.Success) { continue }
        $Major = [int]$Match.Groups[1].Value
        $Minor = [int]$Match.Groups[2].Value
        if ($Major -lt 3 -or ($Major -eq 3 -and $Minor -lt 11)) { continue }
        if (-not $CheckOk) { continue }
        return @{ Exe = $Candidate.Exe; Prefix = $Candidate.Prefix; Text = $VersionText }
    }
    return $null
}

# 1. Find Python 3.11 or newer.
$Found = Find-Python
if (-not $Found) {
    throw "Python 3.11 or newer is required. Install it with: winget install Python.Python.3.12 Then run this script again."
}
Write-Host "Python: $($Found.Text)"

# 2. Create the virtual environment only when it is absent.
$VenvDir = Join-Path $Root ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (Test-Path -LiteralPath $VenvDir) {
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        throw ".venv exists but has no Scripts\python.exe. Remove it and run this script again."
    }
    $VenvVersion = (& $VenvPython --version 2>&1 | Out-String).Trim()
    $VenvMatch = [regex]::Match($VenvVersion, "Python\s+(\d+)\.(\d+)")
    if ($LASTEXITCODE -ne 0 -or -not $VenvMatch.Success -or [int]$VenvMatch.Groups[1].Value -lt 3 -or ([int]$VenvMatch.Groups[1].Value -eq 3 -and [int]$VenvMatch.Groups[2].Value -lt 11)) {
        throw "The existing .venv does not use Python 3.11 or newer. Remove .venv and run this script again."
    }
    Write-Host "Keeping the existing .venv."
} else {
    Write-Host "Creating .venv ..."
    $VenvArgs = @()
    $VenvArgs += $Found.Prefix
    $VenvArgs += @("-m", "venv", ".venv")
    Invoke-Python -Python $Found.Exe -Arguments $VenvArgs
}

# 3. Install the dependencies.
Write-Host "Installing requirements.txt ..."
Invoke-Python -Python $VenvPython -Arguments @("-m", "pip", "install", "-r", "requirements.txt")
if ($env:OWOSELF_VOTE_BROWSER -eq "1") {
    Write-Host "Installing the vote fallback browser ..."
    try {
        Invoke-Python -Python $VenvPython -Arguments @("-m", "playwright", "install", "chromium")
    } catch {
        Write-Host "ERROR: browser install failed. Run: .venv\Scripts\python.exe -m playwright install chromium. The request vote still runs."
    }
} else {
    Write-Host "Skipping the vote fallback browser. Set OWOSELF_VOTE_BROWSER=1 to install it."
}

# 4. Create .env only when it is absent.
$EnvFile = Join-Path $Root ".env"
$EnvExample = Join-Path $Root ".env.example"
if (Test-Path -LiteralPath $EnvFile) {
    Write-Host "Keeping the existing .env."
} else {
    if (-not (Test-Path -LiteralPath $EnvExample)) {
        throw ".env.example is missing. Restore it and run this script again."
    }
    Copy-Item -LiteralPath $EnvExample -Destination $EnvFile
    Write-Host "Created .env from .env.example."
}

function Write-NextSteps {
    param([switch]$Terminal)
    Write-Host ""
    Write-Host "Next steps:"
    Write-Host "  1. Start the bot: .\start.ps1"
    if ($Terminal) {
        Write-Host "  2. Open the dashboard after the start: http://127.0.0.1:8080"
    } else {
        Write-Host "  2. The site serves /welcome while a token or channel is missing."
    }
}

# 5. Ask for the values, or start the site.
if ($NoSetup) {
    Write-Host "Skipping the start because -NoSetup was given."
    Write-NextSteps
    return
}

if ($TerminalSetup) {
    $Wizard = Join-Path $Root "setup.py"
    if (-not (Test-Path -LiteralPath $Wizard)) {
        throw "setup.py is missing. Restore it and run this script again."
    }
    Write-Host ""
    Write-Host "Starting the terminal wizard ..."
    & $VenvPython $Wizard
    if ($LASTEXITCODE -ne 0) {
        Write-Host "The wizard stopped with exit code $LASTEXITCODE."
        Write-Host "Run .\.venv\Scripts\python.exe setup.py again after you fix the value."
        exit $LASTEXITCODE
    }
    Write-NextSteps -Terminal
    return
}

$Bootstrap = Join-Path $Root "bootstrap.py"
if (-not (Test-Path -LiteralPath $Bootstrap)) {
    throw "bootstrap.py is missing. Restore it and run this script again."
}
Write-Host ""
Write-Host "Starting the site ..."
& $VenvPython $Bootstrap
exit $LASTEXITCODE
