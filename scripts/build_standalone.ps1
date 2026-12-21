[CmdletBinding()]
param(
    [switch]$DevLauncherOnly,
    [switch]$SkipZip
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root

try {
    $Python = Join-Path $Root '.venv\Scripts\python.exe'
    if (-not (Test-Path $Python)) {
        throw "Missing virtual environment at $Python. Run 'uv sync' first."
    }

    Write-Host '1. Generating assets/deskbar.ico...'
    & $Python -B -c "from deskbar.app_identity import generate_app_icon; generate_app_icon()"
    if ($LASTEXITCODE -ne 0) { throw 'Icon generation failed.' }

    $Csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (Test-Path $Csc) {
        Write-Host '2. Compiling Deskbar.exe dev launcher...'
        $OutExe = Join-Path $Root 'Deskbar.exe'
        $IconPath = Join-Path $Root 'assets\deskbar.ico'
        $SrcFile = Join-Path $Root 'packaging\DeskbarLauncher.cs'
        & $Csc '/nologo' '/target:winexe' "/out:$OutExe" "/win32icon:$IconPath" '/reference:System.Windows.Forms.dll' $SrcFile
        if ($LASTEXITCODE -ne 0) { throw 'csc.exe failed building Deskbar.exe.' }
    } else {
        Write-Warning 'C# compiler (csc.exe) not found; skipping dev launcher Deskbar.exe.'
    }

    if ($DevLauncherOnly) {
        Write-Host 'Dev launcher rebuild complete.'
        return
    }

    Write-Host '3. Building standalone Deskbar bundle via PyInstaller...'
    $Uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($Uv) {
        $UvExe = $Uv.Source
    } elseif (Test-Path (Join-Path $env:USERPROFILE '.local\bin\uv.exe')) {
        $UvExe = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
    } else {
        throw "Could not find 'uv' on PATH."
    }

    $IconAbs = Join-Path $Root 'assets\deskbar.ico'
    $EntryAbs = Join-Path $Root 'scripts\entry.py'
    $SrcAbs = Join-Path $Root 'src'
    $DistAbs = Join-Path $Root 'dist'
    $WorkAbs = Join-Path $Root 'build'
    $PyInstallerArgs = @(
        'run', '--no-sync', '--with', 'pyinstaller',
        'pyinstaller',
        '--noconfirm',
        '--clean',
        '--windowed',
        '--onedir',
        '--name', 'Deskbar',
        '--icon', $IconAbs,
        '--add-data', "$IconAbs;assets",
        '--paths', $SrcAbs,
        '--hidden-import', 'comtypes.stream',
        '--collect-submodules', 'pycaw',
        '--distpath', $DistAbs,
        '--workpath', $WorkAbs,
        '--specpath', $WorkAbs,
        $EntryAbs
    )
    & $UvExe @PyInstallerArgs
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }

    $BundleDir = Join-Path $Root 'dist\Deskbar'
    if (-not (Test-Path (Join-Path $BundleDir 'Deskbar.exe'))) {
        throw "Expected standalone executable missing at $BundleDir\Deskbar.exe"
    }

    if (-not $SkipZip) {
        $ZipPath = Join-Path $Root 'dist\Deskbar-Windows-x64.zip'
        if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
        Write-Host "4. Packaging $ZipPath..."
        Compress-Archive -Path (Join-Path $BundleDir '*') -DestinationPath $ZipPath -CompressionLevel Optimal
    }

    $InitFile = Join-Path $Root 'src\deskbar\__init__.py'
    $VerMatch = [regex]::Match((Get-Content $InitFile -Raw), '__version__\s*=\s*"([^"]+)"')
    $Version = if ($VerMatch.Success) { $VerMatch.Groups[1].Value } else { '0.4.0' }
    $IssFile = Join-Path $Root 'packaging\deskbar.iss'
    $IsccCmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
    $IsccPath = if ($IsccCmd) {
        $IsccCmd.Source
    } else {
        @(
            'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            'C:\Program Files\Inno Setup 6\ISCC.exe',
            (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
        ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    }
    if ($IsccPath -and (Test-Path $IssFile)) {
        Write-Host "5. Building Deskbar-Setup-$Version.exe via Inno Setup..."
        & $IsccPath "/DMyAppVersion=$Version" $IssFile
        if ($LASTEXITCODE -ne 0) { throw 'Inno Setup build failed.' }
    } else {
        Write-Host '5. Inno Setup (ISCC.exe) not found locally; skipping Setup EXE (CI builds it cleanly).'
    }

    $DistDir = Join-Path $Root 'dist'
    $Artifacts = Get-ChildItem -Path $DistDir -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like 'Deskbar-Setup-*.exe' -or $_.Name -eq 'Deskbar-Windows-x64.zip' } |
        Sort-Object Name
    if ($Artifacts) {
        $SumsPath = Join-Path $DistDir 'SHA256SUMS.txt'
        $Lines = foreach ($Item in $Artifacts) {
            $Hash = (Get-FileHash -Path $Item.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
            "$Hash  $($Item.Name)"
        }
        [System.IO.File]::WriteAllLines($SumsPath, $Lines, [System.Text.UTF8Encoding]::new($false))
        Write-Host "6. Wrote checksums: $SumsPath"
    }

    Write-Host "Standalone build ready: $BundleDir\Deskbar.exe"
} finally {
    Pop-Location
}
