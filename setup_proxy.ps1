# setup_proxy.ps1 - Windows 版 sing-box 代理初始化 (对应原 Linux 版 setup_proxy.sh)
# 读取环境变量 NODE_LINK, 生成 sing-box 配置并在后台启动 socks5://127.0.0.1:1080
# 成功后将 IS_PROXY / PROXY_SERVER 写入 $env:GITHUB_ENV, 供后续步骤使用

$ErrorActionPreference = "Stop"

function Write-EnvLine([string]$line) {
    if ($env:GITHUB_ENV) {
        [System.IO.File]::AppendAllText($env:GITHUB_ENV, $line + "`n", (New-Object System.Text.UTF8Encoding($false)))
    } else {
        Write-Host "[ENV] $line"
    }
}

$NODE_LINK = $env:NODE_LINK
if ([string]::IsNullOrWhiteSpace($NODE_LINK)) {
    Write-Host "[INFO] NODE_LINK 为空, 不使用代理"
    Write-EnvLine "IS_PROXY=false"
    exit 0
}

# ---------------- 下载 sing-box (Windows) ----------------
$version = "1.13.16"
try {
    $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/SagerNet/sing-box/releases/latest" `
        -Headers @{ "User-Agent" = "GitHubActions" } -TimeoutSec 30
    if ($rel.tag_name) {
        $v = ([string]$rel.tag_name).TrimStart("v")
        if ($v -match '^\d+\.\d+\.\d+') { $version = $v }
    }
} catch {
    Write-Host "[WARN] 获取最新版本失败, 使用默认版本 $version"
}

$downloaded = $false
foreach ($v in @($version, "1.13.16")) {
    $zipName = "sing-box-$v-windows-amd64.zip"
    $zipUrl = "https://github.com/SagerNet/sing-box/releases/download/v$v/$zipName"
    try {
        Write-Host "[INFO] 下载 $zipUrl"
        Invoke-WebRequest -Uri $zipUrl -OutFile $zipName -UseBasicParsing -TimeoutSec 180
        $downloaded = $true
        break
    } catch {
        Write-Host "[WARN] 下载 sing-box v$v 失败, 尝试备用版本"
    }
}
if (-not $downloaded) {
    Write-Host "[ERROR] 无法下载 sing-box"
    exit 1
}

Expand-Archive -Path $zipName -DestinationPath . -Force
$exe = Get-ChildItem -Path . -Recurse -Filter "sing-box.exe" | Select-Object -First 1
if (-not $exe) {
    Write-Host "[ERROR] 解压后未找到 sing-box.exe"
    exit 1
}
Copy-Item $exe.FullName ".\sing-box.exe" -Force
Write-Host "[INFO] sing-box.exe 就绪"

# ---------------- 解析 NODE_LINK ----------------
function Split-HostPort([string]$hp) {
    $hp = $hp.Trim().TrimEnd("/")
    $i = $hp.LastIndexOf(":")
    if ($i -lt 0) { return @($hp, "") }
    return @($hp.Substring(0, $i), $hp.Substring($i + 1))
}

function Get-SplitQuery([string]$s) {
    $i = $s.IndexOf("?")
    if ($i -lt 0) { return @($s, "") }
    return @($s.Substring(0, $i), $s.Substring($i + 1))
}

function Get-QueryVal([string]$query, [string]$key) {
    if ([string]::IsNullOrEmpty($query)) { return "" }
    foreach ($part in $query.Split("&")) {
        $kv = $part.Split("=", 2)
        if ($kv[0] -eq $key -and $kv.Length -gt 1) { return $kv[1] }
    }
    return ""
}

function Is-TrueVal([string]$v) {
    return ($v -eq "1" -or $v -eq "true")
}

$link = $NODE_LINK.Trim()
if ($link.Contains("#")) { $link = $link.Substring(0, $link.IndexOf("#")) }
$idx = $link.IndexOf("://")
if ($idx -le 0) {
    Write-Host "[ERROR] 无法解析 NODE_LINK"
    exit 1
}
$proto = $link.Substring(0, $idx).ToLower()
$content = $link.Substring($idx + 3)
Write-Host "[INFO] 节点协议: $proto"

$type = ""; $server = ""; $port = ""; $uuid = ""; $flow = ""
$ttype = "tcp"; $tpath = "/"; $thost = ""; $sec = "none"; $sni = ""
$fp = "chrome"; $pbk = ""; $sid = ""
$password = ""; $up = 100; $down = 100; $obfs = ""; $auth = ""
$congestion = "bbr"; $udp_over_stream = $true; $zerortt = $false
$username = ""; $password2 = ""; $socksver = "5"
$insecure = $false; $alpn = ""

switch ($proto) {
    "vless" {
        $at = $content.IndexOf("@")
        if ($at -lt 0) { Write-Host "[ERROR] vless 链接缺少 @"; exit 1 }
        $uuid = $content.Substring(0, $at)
        $rest = $content.Substring($at + 1)
        $parts = Get-SplitQuery $rest
        $hp = Split-HostPort $parts[0]
        $server = $hp[0]; $port = $hp[1]; $query = $parts[1]
        $type = "vless"
        $flow = Get-QueryVal $query "flow"
        $t = Get-QueryVal $query "type"; if ($t) { $ttype = $t }
        $p = Get-QueryVal $query "path"
        if ($p) { $tpath = [uri]::UnescapeDataString($p).Split("?")[0] }
        $h = Get-QueryVal $query "host"; if ($h) { $thost = $h }
        $s = Get-QueryVal $query "security"; if ($s) { $sec = $s }
        $sn = Get-QueryVal $query "sni"; if ($sn) { $sni = $sn }
        $f = Get-QueryVal $query "fp"; if ($f) { $fp = $f }
        $pb = Get-QueryVal $query "pbk"; if ($pb) { $pbk = $pb }
        $si = Get-QueryVal $query "sid"; if ($si) { $sid = $si }
        if ((Is-TrueVal (Get-QueryVal $query "insecure")) -or (Is-TrueVal (Get-QueryVal $query "allowInsecure"))) { $insecure = $true }
        if (-not $thost) { $thost = $server }
        if (-not $sni) { $sni = $server }
    }
    "vmess" {
        $b64 = $content
        $mod = $b64.Length % 4
        if ($mod -eq 2) { $b64 += "==" } elseif ($mod -eq 3) { $b64 += "=" }
        try {
            $json = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
            $o = $json | ConvertFrom-Json
        } catch {
            Write-Host "[ERROR] VMess 链接解码失败"
            exit 1
        }
        $server = [string]$o.add
        if ($o.port) { $port = [string]$o.port } else { $port = "443" }
        $uuid = [string]$o.id
        if ($o.net) { $ttype = [string]$o.net } else { $ttype = "tcp" }
        if ($o.tls) { $sec = [string]$o.tls } else { $sec = "" }
        if ($o.sni) { $sni = [string]$o.sni }
        if ($o.host) { $thost = [string]$o.host } else { $thost = $server }
        $p = if ($o.path) { [string]$o.path } else { "/" }
        $tpath = [uri]::UnescapeDataString($p).Split("?")[0]
        if ($o.fp) { $fp = [string]$o.fp } else { $fp = "chrome" }
        $type = "vmess"
        if (-not $sni) { $sni = $server }
        if (-not $thost) { $thost = $server }
    }
    "trojan" {
        $at = $content.IndexOf("@")
        if ($at -lt 0) { Write-Host "[ERROR] trojan 链接缺少 @"; exit 1 }
        $password = $content.Substring(0, $at)
        $rest = $content.Substring($at + 1)
        $parts = Get-SplitQuery $rest
        $hp = Split-HostPort $parts[0]
        $server = $hp[0]; $port = $hp[1]; $query = $parts[1]
        $type = "trojan"
        $t = Get-QueryVal $query "type"; if ($t) { $ttype = $t }
        $p = Get-QueryVal $query "path"
        if ($p) { $tpath = [uri]::UnescapeDataString($p).Split("?")[0] }
        $h = Get-QueryVal $query "host"; if ($h) { $thost = $h }
        $sn = Get-QueryVal $query "sni"; if ($sn) { $sni = $sn }
        $f = Get-QueryVal $query "fp"; if ($f) { $fp = $f }
        if ((Is-TrueVal (Get-QueryVal $query "insecure")) -or (Is-TrueVal (Get-QueryVal $query "allowInsecure"))) { $insecure = $true }
        if (-not $thost) { $thost = $server }
        if (-not $sni) { $sni = $server }
    }
    { $_ -in @("hysteria2", "hy2") } {
        $at = $content.IndexOf("@")
        if ($at -ge 0) { $auth = $content.Substring(0, $at); $rest = $content.Substring($at + 1) } else { $auth = ""; $rest = $content }
        $parts = Get-SplitQuery $rest
        $hp = Split-HostPort ($parts[0].TrimEnd("/"))
        $server = $hp[0]; $port = $hp[1]; $query = $parts[1]
        $type = "hysteria2"
        $ob = Get-QueryVal $query "obfs"; if ($ob) { $obfs = $ob }
        $sn = Get-QueryVal $query "sni"; if ($sn) { $sni = $sn }
        $f = Get-QueryVal $query "fp"; if ($f) { $fp = $f }
        if ((Is-TrueVal (Get-QueryVal $query "insecure")) -or (Is-TrueVal (Get-QueryVal $query "allowInsecure"))) { $insecure = $true }
        if (-not $sni) { $sni = $server }
    }
    "tuic" {
        $at = $content.IndexOf("@")
        if ($at -lt 0) { Write-Host "[ERROR] tuic 链接缺少 @"; exit 1 }
        $uuid_pass = $content.Substring(0, $at)
        $rest = $content.Substring($at + 1)
        $uuid_pass_clean = $uuid_pass -replace "%3A", ":"
        $ci = $uuid_pass_clean.LastIndexOf(":")
        if ($ci -ge 0) {
            $uuid = $uuid_pass_clean.Substring(0, $ci)
            $password2 = $uuid_pass_clean.Substring($ci + 1)
        } else {
            $uuid = $uuid_pass_clean
            $password2 = ""
        }
        $parts = Get-SplitQuery $rest
        $hp = Split-HostPort $parts[0]
        $server = $hp[0]; $port = $hp[1]; $query = $parts[1]
        $type = "tuic"
        $sn = Get-QueryVal $query "sni"; if ($sn) { $sni = $sn }
        $f = Get-QueryVal $query "fp"; if ($f) { $fp = $f }
        if ((Is-TrueVal (Get-QueryVal $query "insecure")) -or (Is-TrueVal (Get-QueryVal $query "allowInsecure"))) { $insecure = $true }
        $cc = Get-QueryVal $query "congestion_control"; if ($cc) { $congestion = $cc }
        $al = Get-QueryVal $query "alpn"; if ($al) { $alpn = $al }
        if (-not $sni) { $sni = $server }
    }
    "anytls" {
        $at = $content.IndexOf("@")
        if ($at -lt 0) { Write-Host "[ERROR] anytls 链接缺少 @"; exit 1 }
        $password = $content.Substring(0, $at)
        $rest = $content.Substring($at + 1)
        $parts = Get-SplitQuery $rest
        $hp = Split-HostPort $parts[0]
        $server = $hp[0]; $port = $hp[1]; $query = $parts[1]
        $type = "anytls"
        $sn = Get-QueryVal $query "sni"; if ($sn) { $sni = $sn }
        $f = Get-QueryVal $query "fp"; if ($f) { $fp = $f }
        if ((Is-TrueVal (Get-QueryVal $query "insecure")) -or (Is-TrueVal (Get-QueryVal $query "allowInsecure"))) { $insecure = $true }
        if (-not $sni) { $sni = $server }
    }
    { $_ -in @("socks5", "socks") } {
        $at = $content.IndexOf("@")
        if ($at -ge 0) {
            $user_pass = $content.Substring(0, $at)
            $host_port = $content.Substring($at + 1)
            $decoded = ""
            try {
                $decoded = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($user_pass))
            } catch { $decoded = "" }
            if ($decoded -and $decoded.Contains(":")) {
                $ci = $decoded.IndexOf(":")
                $username = $decoded.Substring(0, $ci)
                $password2 = $decoded.Substring($ci + 1)
            } elseif ($user_pass.Contains(":")) {
                $ci = $user_pass.IndexOf(":")
                $username = $user_pass.Substring(0, $ci)
                $password2 = $user_pass.Substring($ci + 1)
            } else {
                $username = $user_pass
                $password2 = ""
            }
        } else {
            $host_port = $content
        }
        $hp = Split-HostPort $host_port
        $server = $hp[0]; $port = $hp[1]; $type = "socks"
    }
    default {
        Write-Host "[ERROR] 不支持的协议: $proto"
        exit 1
    }
}

if ([string]::IsNullOrEmpty($server) -or [string]::IsNullOrEmpty($port)) {
    Write-Host "[ERROR] 节点 server/port 解析失败"
    exit 1
}

# ---------------- 生成 sing-box 配置 ----------------
$outbound = [ordered]@{
    type        = $type
    tag         = "proxy"
    server      = $server
    server_port = [int]$port
}

switch ($type) {
    "vless" {
        $outbound.uuid = $uuid
        if ($flow) { $outbound.flow = $flow }
        if ($ttype -ne "tcp") {
            $outbound.transport = @{ type = $ttype; path = $tpath; headers = @{ Host = $thost } }
        }
        $tlsEnabled = ($sec -eq "tls" -or $sec -eq "reality")
        $tls = [ordered]@{
            enabled     = $tlsEnabled
            server_name = $sni
            insecure    = $insecure
            utls        = @{ enabled = $true; fingerprint = $fp }
        }
        if ($sec -eq "reality") {
            $tls.reality = @{ enabled = $true; public_key = $pbk; short_id = $sid }
        }
        $outbound.tls = $tls
    }
    "vmess" {
        $outbound.uuid = $uuid
        $outbound.security = "auto"
        $outbound.transport = @{ type = $ttype; path = $tpath; headers = @{ Host = $thost } }
        $outbound.tls = @{
            enabled     = ($sec -eq "tls")
            server_name = $sni
            insecure    = $insecure
            utls        = @{ enabled = $true; fingerprint = $fp }
        }
    }
    "trojan" {
        $outbound.password = $password
        $outbound.transport = @{ type = $ttype; path = $tpath; headers = @{ Host = $thost } }
        $outbound.tls = @{
            enabled     = $true
            server_name = $sni
            insecure    = $insecure
            utls        = @{ enabled = $true; fingerprint = $fp }
        }
    }
    "hysteria2" {
        $outbound.up_mbps = $up
        $outbound.down_mbps = $down
        if ($obfs) { $outbound.obfs = @{ type = "salamander"; password = $obfs } }
        if ($auth) { $outbound.password = $auth }
        $outbound.tls = @{ enabled = $true; server_name = $sni; insecure = $insecure }
    }
    "tuic" {
        $outbound.uuid = $uuid
        if ($password2) { $outbound.password = $password2 }
        $outbound.congestion_control = $congestion
        $outbound.udp_over_stream = $udp_over_stream
        $outbound.zero_rtt_handshake = $zerortt
        $tls = [ordered]@{ enabled = $true; server_name = $sni; insecure = $insecure }
        if ($alpn) { $tls.alpn = @($alpn) }
        $outbound.tls = $tls
    }
    "anytls" {
        $outbound.password = $password
        $outbound.tls = @{
            enabled     = $true
            server_name = $sni
            insecure    = $insecure
            utls        = @{ enabled = $true; fingerprint = $fp }
        }
    }
    "socks" {
        if ($username) { $outbound.username = $username }
        if ($password2) { $outbound.password = $password2 }
        $outbound.version = $socksver
    }
}

$config = [ordered]@{
    log       = @{ level = "warn" }
    inbounds  = @(
        @{ type = "socks"; tag = "socks-in"; listen = "127.0.0.1"; listen_port = 1080 },
        @{ type = "http"; tag = "http-in"; listen = "127.0.0.1"; listen_port = 1081 }
    )
    outbounds = @($outbound)
}

$json = $config | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText((Join-Path (Get-Location) "sing-box-config.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "[INFO] 已生成 sing-box-config.json"

# ---------------- 启动 sing-box 并检测 ----------------
Get-Process sing-box -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

$proc = Start-Process -FilePath ".\sing-box.exe" -ArgumentList @("run", "-c", "sing-box-config.json") `
    -RedirectStandardOutput "sing-box.log" -RedirectStandardError "sing-box.err" `
    -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 5

if ($proc.HasExited) {
    Write-Host "[ERROR] sing-box 启动失败:"
    if (Test-Path sing-box.log) { Get-Content sing-box.log -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { Write-Host $_ } }
    if (Test-Path sing-box.err) { Get-Content sing-box.err -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { Write-Host $_ } }
    exit 1
}

for ($i = 1; $i -le 3; $i++) {
    $out = & curl.exe -x "socks5://127.0.0.1:1080" -s --max-time 15 "https://api.ipify.org" 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) {
        Write-Host "[INFO] 代理可用, 出口 IP: $out"
        Write-EnvLine "IS_PROXY=true"
        Write-EnvLine "PROXY_SERVER=socks5://127.0.0.1:1080"
        exit 0
    }
    Write-Host "[WARN] 代理检测失败 ($i/3)..."
    Start-Sleep -Seconds 3
}

Write-Host "[ERROR] 代理不可用"
if (Test-Path sing-box.log) { Get-Content sing-box.log -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { Write-Host $_ } }
if (Test-Path sing-box.err) { Get-Content sing-box.err -ErrorAction SilentlyContinue | Select-Object -Last 20 | ForEach-Object { Write-Host $_ } }
exit 1
