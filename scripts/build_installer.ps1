# 在项目根生成 dist\ACM出数据_Setup.exe
# 有 Inno Setup 的 ISCC.exe 时用它打包；否则用 packaging\SetupStub.cs 打成单个安装包。
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }

& $Py -m pip install "pyinstaller>=6.0" -i https://pypi.tuna.tsinghua.edu.cn/simple
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Py -m PyInstaller --noconfirm --clean (Join-Path $Root "packaging\get_data.spec")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$AppDir = Join-Path $Root "dist\ACM出数据"
Copy-Item (Join-Path $Root "packaging\使用说明.txt") (Join-Path $AppDir "使用说明.txt") -Force

$Iscc = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not $Iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Iscc = $cmd.Source }
}

$SetupExe = Join-Path $Root "dist\ACM出数据_Setup.exe"
if ($Iscc) {
    & $Iscc (Join-Path $Root "packaging\get_data.iss")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "未找到 ISCC.exe，改用自带安装器生成单个 Setup.exe"
    $Zip = Join-Path $Root "dist\payload.zip"
    $Stub = Join-Path $Root "packaging\setup_stub.exe"
    $Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    if (Test-Path $Zip) { Remove-Item $Zip -Force }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($AppDir, $Zip)
    & $Csc /nologo /target:winexe /out:$Stub `
        /r:System.Windows.Forms.dll /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll `
        (Join-Path $Root "packaging\SetupStub.cs")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (Test-Path $SetupExe) { Remove-Item $SetupExe -Force }
    $out = [System.IO.File]::Create($SetupExe)
    try {
        $stubBytes = [System.IO.File]::ReadAllBytes($Stub)
        $out.Write($stubBytes, 0, $stubBytes.Length)
        $zipOffset = $out.Position
        $zipStream = [System.IO.File]::OpenRead($Zip)
        try { $zipStream.CopyTo($out) } finally { $zipStream.Dispose() }
        $marker = [System.Text.Encoding]::ASCII.GetBytes("GETDATA_PAYLOAD_V1")
        $out.Write($marker, 0, $marker.Length)
        $off = [System.BitConverter]::GetBytes([int64]$zipOffset)
        $out.Write($off, 0, $off.Length)
    } finally { $out.Dispose() }
    Remove-Item $Zip -Force -ErrorAction SilentlyContinue
}

Write-Host "安装包：$SetupExe"
