# 只读、离线。仅检查分发文件，不枚举录音、工作笔记或账号配置。
param([switch]$Quiet)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$base = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
function Read-MeetingMetadata([string]$name) {
    $file = [IO.Path]::Combine($base,$name)
    if ([IO.File]::GetAttributes($file) -band [IO.FileAttributes]::ReparsePoint) { throw "清单不应为链接 $name" }
    return ([IO.File]::ReadAllText($file,[Text.Encoding]::UTF8) | ConvertFrom-Json)
}
$info = Read-MeetingMetadata 'VERSION.json'
$m = Read-MeetingMetadata '发布清单.json'
if ($info.version -cne '2.1.1' -or $info.workbuddy -cne 'stable' -or $info.doubao -cne 'preview' -or
    $info.license -cne 'LicenseRef-MeetingAssistant-Personal-1.0' -or $info.commercial_use -cne 'prior-written-authorization' -or $info.license_file -cne 'LICENSE' -or
    $m.version -cne $info.version -or $m.schema -ne 1 -or $m.count -ne @($m.files.PSObject.Properties).Count -or $m.count -ne $info.file_count) {
    throw '版本说明与发布清单不一致，请重新解压原版压缩包。'
}
foreach($item in @('VERSION.json','LICENSE','历史许可/MIT-v2.1.0.txt','会议入口.py','运行环境/verify.ps1','运行环境/start.ps1','运行环境/deps.py','会后处理/云端交接/handoff.py','.codebuddy/skills/meeting-organize/SKILL.md','.doubao/skills/meeting-organize/SKILL.md')) {
    if (-not $m.files.PSObject.Properties[$item]) { throw "缺少校验条目 $item" }
}
$errors = @()
$h = [Security.Cryptography.SHA256]::Create()
try {
    foreach($prop in $m.files.PSObject.Properties) {
        $rel = $prop.Name
        if ($rel -match '(^/|(^|/)\.{1,2}(/|$)|[\\:*?"<>|\x00-\x1F]|//)' -or [string]$prop.Value -cnotmatch '^[a-f0-9]{64}$') { throw '文件清单格式无效' }
        try {
            $path = $base
            foreach($part in $rel.Split('/')) {
                $path = [IO.Path]::Combine($path,$part)
                if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { throw '目录或文件为链接' }
            }
            $stream = [IO.File]::OpenRead($path)
            try { $hash = [BitConverter]::ToString($h.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
            finally { $stream.Dispose() }
            if ($hash -cne $prop.Value) { $errors += $rel }
        } catch { $errors += $rel }
    }
} finally { $h.Dispose() }
if ($errors.Count) {
    throw ('版本校验未通过，缺少或改动了 ' + ($errors -join '、') + '。请解压原版到新目录，保留原有会议资料。')
}
if (-not $Quiet) {
    Write-Host '个人非商业使用免费，商用须事先取得书面授权。详见 LICENSE。'
    Write-Host ("会议助手 V" + $info.version + " 通过  " + $m.count + " 个文件与发布清单一致。")
    Write-Host 'WorkBuddy 正式版  |  豆包工作试用  |  仅核对本机文件，不检查账号或云端。'
}
