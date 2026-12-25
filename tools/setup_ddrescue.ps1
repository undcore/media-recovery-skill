# CI-only GNU ddrescue setup. Run with pwsh on a GitHub-hosted Windows runner.
param([switch]$Cleanup)

$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
    $env:RUNNER_OS -cne 'Windows' -or $env:RUNNER_ARCH -cne 'X64' -or -not $env:RUNNER_TEMP) {
    throw 'GNU ddrescue setup requires a GitHub-hosted Windows x64 runner.'
}
$runnerTemp = Get-Item -LiteralPath $env:RUNNER_TEMP
if (-not $runnerTemp.PSIsContainer -or ($runnerTemp.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    $runnerTemp.FullName -notmatch '^[a-zA-Z]:[\\]' -or $runnerTemp.FullName -match '["\r\n]') {
    throw 'The runner temporary directory is invalid.'
}
$install = Join-Path $runnerTemp.FullName 'cygwin64'
$scratch = Join-Path $runnerTemp.FullName "cygwin-ddrescue-setup-$([guid]::NewGuid().ToString('N'))"

function Remove-RunnerChild([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($null -eq $item) { return }
    if (-not $item.PSIsContainer -or $item.Parent.FullName -ne $runnerTemp.FullName -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Name -notmatch '^(cygwin64|cygwin-ddrescue-setup-[0-9a-f]{32})$') {
        throw 'Refusing to remove a directory outside the isolated runner installation.'
    }
    Remove-Item -LiteralPath $item.FullName -Recurse -Force
}

if ($Cleanup) {
    Remove-RunnerChild $install
    return
}
if (Test-Path -LiteralPath $install) {
    throw 'The isolated Cygwin destination already exists.'
}

$gpgCandidates = @(
    (Join-Path $env:ProgramFiles 'Git/usr/bin/gpg.exe'),
    (Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'GnuPG/bin/gpg.exe')
)
$gpg = $gpgCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $gpg) {
    $command = Get-Command gpg.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($command) { $gpg = $command.Source }
}
if (-not $gpg) {
    throw 'GnuPG is required to verify the Cygwin installer.'
}

# https://cygwin.com/install.html publishes this fingerprint and the detached signature.
$fingerprint = '56405CF6FCC81574682A5D561A698DE9E2E56300'
$null = New-Item -ItemType Directory -Path $scratch
try {
    $gpgHome = Join-Path $scratch 'gpg'
    $packages = Join-Path $scratch 'packages'
    $null = New-Item -ItemType Directory -Path $gpgHome, $packages
    $setup = Join-Path $scratch 'setup-x86_64.exe'
    $signature = Join-Path $scratch 'setup-x86_64.exe.sig'
    $publicKey = Join-Path $scratch 'cygwin.asc'
    Invoke-WebRequest -Uri 'https://cygwin.com/setup-x86_64.exe' -OutFile $setup -TimeoutSec 60
    Invoke-WebRequest -Uri 'https://cygwin.com/setup-x86_64.exe.sig' -OutFile $signature -TimeoutSec 30
    Invoke-WebRequest -Uri 'https://cygwin.com/key/pubring.asc' -OutFile $publicKey -TimeoutSec 30
    # Relative paths work with both Git for Windows' MSYS build and native GnuPG.
    Push-Location -LiteralPath $scratch
    try {
        & $gpg --batch --no-options --homedir ./gpg --no-autostart --import cygwin.asc 2>$null
        if ($LASTEXITCODE -ne 0) { throw 'Failed to import the official Cygwin key.' }
        $status = @(& $gpg --batch --no-options --homedir ./gpg --no-autostart --status-fd 1 --verify setup-x86_64.exe.sig setup-x86_64.exe 2>$null)
        $verificationExit = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $expectedSignature = '^\[GNUPG:\] VALIDSIG (?:{0}(?: |$)|.* {0}$)' -f $fingerprint
    if ($verificationExit -ne 0 -or
        $status -match '^\[GNUPG:\] (BADSIG|ERRSIG|EXPSIG|EXPKEYSIG|REVKEYSIG) ' -or
        -not ($status -match $expectedSignature)) {
        throw 'The Cygwin installer signature is invalid or was made with a different key.'
    }

    # Keep Cygwin's built-in verification of mirror metadata and package digests active.
    $arguments = @(
        '--quiet-mode', '--no-admin', '--no-shortcuts', '--no-replaceonreboot',
        '--only-site', '--site', 'https://mirrors.kernel.org/sourceware/cygwin/',
        '--root', ('"{0}"' -f $install),
        '--local-package-dir', ('"{0}"' -f $packages),
        '--packages', 'ddrescue'
    )
    $process = Start-Process -FilePath $setup -ArgumentList $arguments -WorkingDirectory $scratch -PassThru -WindowStyle Hidden
    try {
        if (-not $process.WaitForExit(240000)) {
            $process.Kill($true)
            $process.WaitForExit()
            throw 'The Cygwin installer timed out.'
        }
        if ($process.ExitCode -ne 0) {
            throw "The Cygwin installer exited with code $($process.ExitCode)."
        }
    } finally {
        $process.Dispose()
    }

    $ddrescue = Join-Path $install 'bin/ddrescue.exe'
    if (-not (Test-Path -LiteralPath $ddrescue -PathType Leaf)) {
        throw 'The GNU ddrescue executable was not installed.'
    }
    $version = @(& $ddrescue --version)
    if ($LASTEXITCODE -ne 0 -or -not ($version -match '^GNU ddrescue [0-9]+\.[0-9]+')) {
        throw 'GNU ddrescue did not return its version.'
    }
    Write-Output $version[0]
} catch {
    Remove-RunnerChild $install
    throw
} finally {
    Remove-RunnerChild $scratch
}
