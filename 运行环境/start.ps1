# Windows PowerShell 5.1，使用嵌入式 Python。此文件保留 UTF-8 BOM。
# 只用位置参数，避免 PowerShell 把调用脚本的 --actor、--title 等当成引导选项。
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$ProgressPreference = 'SilentlyContinue'
$mode = 'record'
if ($args.Count) { $mode = [string]$args[0] }
if ($mode -notin @('record','python','doctor','captions')) { throw '可用模式为 record、doctor、captions 和 python。' }
if ($mode -eq 'python' -and $args.Count -lt 2) { throw '请在 python 后指定脚本名。' }
if ($mode -in @('doctor','captions') -and $args.Count -gt 1) { throw '该模式不需要附加参数。' }
if (-not [Environment]::Is64BitOperatingSystem -or
    $env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') {
    throw '此便携包适用于 Windows x64。'
}

# 在准备运行库前校验分发内容。避免自动读取用户会议和账号文件。
& (Join-Path $PSScriptRoot 'verify.ps1') -Quiet
if ($mode -in @('record','doctor')) { Write-Host '会议助手 V2.1.1  |  文件校验通过  |  WorkBuddy 正式  ·  豆包工作试用' }
if ($mode -in @('record','doctor','captions')) { Write-Host '个人非商业使用免费，商用须事先取得书面授权。详见 LICENSE。' }

$base = $env:MEETING_CLOUD_HOME
if ([string]::IsNullOrWhiteSpace($base)) {
    $base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'MeetingStudioCloud'
}
if ($base -notmatch '^[A-Za-z]:[\\/]') { throw '运行环境缓存请使用本机磁盘的绝对路径。' }
$base = [IO.Path]::GetFullPath($base)
$null = [IO.Directory]::CreateDirectory($base)
$env:MEETING_CLOUD_HOME = $base
$version = '3.13.14'
$folder = Join-Path $base "python-$version-x64"
$zip = Join-Path $base "python-$version-embed-amd64.zip"
$python = Join-Path $folder 'python.exe'
$fingerprint = '90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907'
$source = "https://www.python.org/ftp/python/$version/python-$version-embed-amd64.zip"
$manifest = '.meeting-python.json'

function Get-MeetingHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $algorithm.Dispose() }
}

function Test-MeetingRuntime([string]$Dir) {
    try {
        $index = Join-Path $Dir $manifest
        if (-not [IO.File]::Exists($index)) { return $false }
        $data = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($index))
        if ($data.zip -ne $fingerprint -or $data.files.Count -lt 10) { return $false }
        foreach ($item in $data.files) {
            if ($item.name -ne [IO.Path]::GetFileName($item.name)) { return $false }
            $file = Join-Path $Dir $item.name
            if (-not [IO.File]::Exists($file) -or (Get-MeetingHash $file) -ne $item.sha) { return $false }
        }
        foreach ($name in @('python.exe','python313.dll','python313.zip','python313._pth','_ssl.pyd')) {
            if ($name -notin $data.files.name) { return $false }
        }
        return $true
    } catch { return $false }
}

function Install-MeetingRuntime {
    if (Test-MeetingRuntime $folder) { return }
    if (-not [IO.File]::Exists($zip) -or (Get-MeetingHash $zip) -ne $fingerprint) {
        [Console]::Error.WriteLine('首次准备独立 Python，正在下载及校验。')
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        for ($i=1; $i -le 3; $i++) {
            $part = Join-Path $base ('python-' + [Guid]::NewGuid().ToString('N') + '.part')
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $source -OutFile $part -TimeoutSec 120
                if ((Get-MeetingHash $part) -ne $fingerprint) { throw 'Python 下载校验失败。' }
                if ([IO.File]::Exists($zip)) { [IO.File]::Replace($part,$zip,$zip+'.old-'+[Guid]::NewGuid().ToString('N')) }
                else { [IO.File]::Move($part,$zip) }
                break
            } catch {
                if ($i -eq 3) { throw }
                Start-Sleep -Seconds 2
            } finally {
                if ([IO.File]::Exists($part)) { [IO.File]::Delete($part) }
            }
        }
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stage = Join-Path $base ('python-stage-' + [Guid]::NewGuid().ToString('N'))
    [IO.Compression.ZipFile]::ExtractToDirectory($zip,$stage)
    $files = @(foreach ($item in [IO.Directory]::GetFiles($stage)) {
        @{ name = [IO.Path]::GetFileName($item); sha = (Get-MeetingHash $item) }
    })
    $data = ConvertTo-Json -InputObject @{zip=$fingerprint;files=$files} -Compress -Depth 4
    [IO.File]::WriteAllText((Join-Path $stage $manifest),$data)
    if (-not (Test-MeetingRuntime $stage)) { throw 'Python 解压不完整，请检查磁盘空间。' }
    if ([IO.Directory]::Exists($folder)) {
        if ([IO.File]::GetAttributes($folder) -band [IO.FileAttributes]::ReparsePoint) { throw 'Python 目录不能为链接。' }
        [IO.Directory]::Move($folder, $folder+'.old-'+[Guid]::NewGuid().ToString('N'))
    }
    [IO.Directory]::Move($stage,$folder)
}

# 并发打开多个录音窗口时，只锁定安装阶段。
$mutex = [Threading.Mutex]::new($false,'Local\MeetingStudioCloud-Python-31314')
$held = $false
try {
    try { $held = $mutex.WaitOne(420000) }
    catch [Threading.AbandonedMutexException] { $held = $true }
    if (-not $held) { throw '独立 Python 仍在准备中，请稍后再试。' }
    Install-MeetingRuntime
} finally {
    if ($held) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}

$pass = [string[]]@()
if ($args.Count -gt 1) { $pass = [string[]]$args[1..($args.Count-1)] }
# 通过进程内 JSON 转交，避开 PowerShell 5.1 二次解析引号和空格。
$env:MEETING_CLOUD_ARGS = ConvertTo-Json -InputObject $pass -Compress
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
& $python -B -u -X utf8 (Join-Path $PSScriptRoot 'deps.py') $mode.ToLowerInvariant()
exit $LASTEXITCODE
