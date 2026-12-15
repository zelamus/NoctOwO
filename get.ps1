# get.ps1 - install and start NoctOwo with one command.
#
#   irm https://raw.githubusercontent.com/zelamus/NoctOwO/main/get.ps1 | iex
#
# The script clones the project into $env:OWOSELF_DIR (default:
# $HOME\NoctOwO), updates an existing clone, then runs install.ps1.
#
# Environment:
#   OWOSELF_DIR     target folder (default: $HOME\NoctOwO)
#   OWOSELF_REPO    git URL (default: the NoctOwo repository)
#   OWOSELF_BRANCH  branch to clone (default: main)
$ErrorActionPreference = "Stop"

$Repo = if ($env:OWOSELF_REPO) { $env:OWOSELF_REPO } else { "https://github.com/zelamus/NoctOwO.git" }
$Branch = if ($env:OWOSELF_BRANCH) { $env:OWOSELF_BRANCH } else { "main" }
$Target = if ($env:OWOSELF_DIR) { $env:OWOSELF_DIR } else { Join-Path $HOME "NoctOwO" }

Write-Host ""
Write-Host "  NoctOwo installer"
Write-Host ""

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "git is required. Install it with: winget install Git.Git"
}

$PythonOk = $false
foreach ($Name in @("python", "python3", "py")) {
    $Command = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $Command) { continue }
    $Prefix = if ($Name -eq "py") { @("-3") } else { @() }
    $PreviousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $VersionText = (& $Command.Source @Prefix --version 2>&1 | Out-String).Trim()
    $ErrorActionPreference = $PreviousPreference
    if ($LASTEXITCODE -ne 0) { continue }
    $Match = [regex]::Match($VersionText, "Python\s+(\d+)\.(\d+)")
    if (-not $Match.Success) { continue }
    if ([int]$Match.Groups[1].Value -gt 3 -or ([int]$Match.Groups[1].Value -eq 3 -and [int]$Match.Groups[2].Value -ge 11)) {
        $PythonOk = $true
        break
    }
}
if (-not $PythonOk) {
    throw "Python 3.11 or newer is required. Install it with: winget install Python.Python.3.12"
}

if (Test-Path (Join-Path $Target ".git")) {
    Write-Host "Updating $Target ..."
    & git -C "$Target" pull --ff-only
    if ($LASTEXITCODE -ne 0) {
        throw "git pull failed. Check the network and the access to $Repo."
    }
} elseif ((Test-Path $Target) -and (Get-ChildItem -LiteralPath $Target -Force | Select-Object -First 1)) {
    throw "$Target exists and is not a git clone. Set OWOSELF_DIR to another folder."
} else {
    Write-Host "Cloning into $Target ..."
    & git clone --depth 1 --branch "$Branch" "$Repo" "$Target"
    if ($LASTEXITCODE -ne 0) {
        throw "git clone failed. Check the network and the repository URL: $Repo."
    }
}

$Installer = Join-Path $Target "install.ps1"
if (-not (Test-Path -LiteralPath $Installer)) {
    throw "install.ps1 is missing from $Target."
}

Write-Host ""
Write-Host "Installing ..."
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$Installer" -Dir "$Target"
if ($LASTEXITCODE -ne 0) {
    throw "The installer stopped with exit code $LASTEXITCODE."
}
