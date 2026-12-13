param(
    [string]$PythonExe = 'python',
    [string]$CompilerPath = '',
    [string]$DeployDir = '',
    [string]$AppVersion = '1.0.7'
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (!$DeployDir) { $DeployDir = Join-Path $projectRoot 'release' }
if (!$CompilerPath) {
    $CompilerPath = @(
        (Get-Command ISCC.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
}
if (!$CompilerPath) { throw 'Inno Setup 6 (ISCC.exe) not found' }
$stage = Join-Path $projectRoot ('build\' + [Guid]::NewGuid().ToString('N'))
$iconFile = Join-Path $projectRoot 'assets\spark.ico'
$spec = Join-Path $PSScriptRoot 'Spark.spec'
$iss = Join-Path $PSScriptRoot 'installer\Spark.iss'
$work = Join-Path $stage 'work'
$appDir = Join-Path $stage 'Spark'
$installerOut = Join-Path $stage 'installer'
New-Item -ItemType Directory -Path $installerOut -Force | Out-Null
& $PythonExe -B -m PyInstaller --noconfirm --clean --distpath $stage --workpath $work $spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
& $PythonExe -B (Join-Path $PSScriptRoot 'package_notices.py') $appDir
if ($LASTEXITCODE -ne 0) { throw 'Bundle check failed' }
$check = Start-Process -FilePath (Join-Path $appDir 'Spark.exe') -ArgumentList '--self-check' -Wait -PassThru -WindowStyle Hidden
if ($check.ExitCode -ne 0) { throw 'Offline desktop check failed' }
& $CompilerPath "/DAppDir=$appDir" "/DAppVersion=$AppVersion" "/DIconFile=$iconFile" "/DInstallerOutput=$installerOut" $iss
if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed' }
New-Item -ItemType Directory -Path $DeployDir -Force | Out-Null
$target = Join-Path $DeployDir "Spark-$AppVersion-Windows-x64.exe"
Copy-Item -LiteralPath (Join-Path $installerOut 'Spark-Setup.exe') -Destination $target
Write-Output "Package $target"
Write-Output "SHA256 $((Get-FileHash -LiteralPath $target).Hash)"
Write-Output "Stage $stage"
