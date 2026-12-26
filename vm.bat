<# :
@echo off
rem vm.bat - Oracle VM control panel (batch + PowerShell in one file)
rem Put vm.bat, vm.py, bot.py, ssh-key.key and the web folder (web\<name>\install.sh) in the same folder (USB drive).
rem Drag files onto vm.bat to upload them to the VM.
chcp 65001 >nul
set "VMBAT=%~f0"
set "VMARGS=%*"
powershell -NoProfile -STA -ExecutionPolicy Bypass -Command "iex ([IO.File]::ReadAllText($env:VMBAT, [Text.Encoding]::UTF8))"
if errorlevel 1 pause
exit /b
#>

# ───────────────────────── 以下是 PowerShell ─────────────────────────
# 第一次執行會問 VM 的 IP、帳號、金鑰檔，存到 vm.bat 旁邊的 vm.conf（可以用記事本改）

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$Here = Split-Path -Parent $env:VMBAT
$ConfFile = Join-Path $Here 'vm.conf'
try { $Host.UI.RawUI.WindowTitle = 'Oracle VM 控制面板' } catch {}

# 和 vm.py 約定的結束代碼：vm 按 u 選上傳時，用它們請 vm.bat 開選檔案視窗
$Codes  = @{ pack = 41; world = 42; mods = 43; web = 44 }
$Dirs   = @{ pack = 'server-inbox'; world = 'world-inbox'; mods = 'mods-inbox'; web = 'web-inbox' }
$Labels = @{ pack = '整合包'; world = '地圖'; mods = '模組 .jar'; web = '網站檔案' }
$WebLocal = Join-Path $Here 'web'   # 和 vm.bat 放在一起的網站程式、VPN：web\<名稱>\install.sh
$DownloadCode = 45                  # vm 請 vm.bat 把 ~/.vm-download 的檔案（VPN 裝置設定檔）下載到電腦

function Say([string]$t, [string]$c = 'Gray') { Write-Host $t -ForegroundColor $c }
function Wait-Enter { [void](Read-Host '按 Enter 繼續') }
function Ask-YesNo([string]$q, [bool]$def = $true) {
    $hint = if ($def) { 'Y/n' } else { 'y/N' }
    $v = (Read-Host "$q [$hint]").Trim().ToLower()
    if (-not $v) { return $def }
    return ($v -eq 'y' -or $v -eq 'yes')
}

# ───────── 連線設定（vm.conf） ─────────

function Read-Conf {
    $c = @{ host = ''; user = 'ubuntu'; key = 'ssh-key.key' }
    if (Test-Path -LiteralPath $ConfFile) {
        foreach ($l in Get-Content -LiteralPath $ConfFile -Encoding UTF8) {
            if ($l -match '^\s*([A-Za-z]+)\s*=\s*(.*?)\s*$') { $c[$matches[1].ToLower()] = $matches[2] }
        }
    }
    return $c
}

function Save-Conf($c) {
    $lines = @('# vm.bat 的連線設定（可以用記事本改，或在 vm.bat 選 5）',
               "host=$($c.host)", "user=$($c.user)", "key=$($c.key)")
    [IO.File]::WriteAllLines($ConfFile, [string[]]$lines, (New-Object Text.UTF8Encoding $false))
}

function Resolve-KeyPath([string]$k) {
    if ([IO.Path]::IsPathRooted($k)) { return $k }
    return (Join-Path $Here $k)
}

function Edit-Conf($c) {
    Say ''
    Say '== 連線設定 ==' Cyan
    while ($true) {
        $cur = if ($c.host) { " [$($c.host)]" } else { '' }
        $v = (Read-Host "VM 的公用 IP（Oracle 主控台 → 執行個體頁面）$cur").Trim()
        if (-not $v) { $v = $c.host }
        if ($v -match '^[A-Za-z0-9.\-:]+$') { $c.host = $v; break }
        Say '格式不對，請輸入像 203.0.113.10 這樣的 IP' Yellow
    }
    $v = (Read-Host "VM 帳號 [$($c.user)]").Trim()
    if ($v) { $c.user = $v }
    while ($true) {
        $v = (Read-Host "金鑰檔（和 vm.bat 放一起只要打檔名，也可以把檔案拖進這個視窗）[$($c.key)]").Trim().Trim('"')
        if (-not $v) { $v = $c.key }
        $p = Resolve-KeyPath $v
        if (Test-Path -LiteralPath $p -PathType Leaf) {
            # 金鑰和 vm.bat 在同一個資料夾時只記檔名：換電腦、隨身碟代號變了也能用
            $dir = Split-Path -Parent (Resolve-Path -LiteralPath $p).Path
            if ($dir.TrimEnd('\') -eq $Here.TrimEnd('\')) { $v = Split-Path -Leaf $p }
            $c.key = $v
            break
        }
        Say "找不到 $p" Yellow
    }
    Save-Conf $c
    Say "已存到 $ConfFile" Green
    return $c
}

# ───────── 金鑰：複製到這台電腦並鎖定權限，用完刪掉 ─────────

$Script:KeyCopy = $null
$Script:Cleaner = $false

function Use-Key {
    if ($Script:KeyCopy -and (Test-Path -LiteralPath $Script:KeyCopy)) { return $true }
    $src = Resolve-KeyPath $Conf.key
    if (-not (Test-Path -LiteralPath $src)) {
        Say "找不到金鑰 $src（主選單選 5 修改連線設定）" Red
        return $false
    }
    # OpenSSH 不接受別人也能讀的金鑰（隨身碟上的檔案就是），所以先複製再鎖定
    $dir = Join-Path $env:USERPROFILE '.ssh'
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
    $dst = Join-Path $dir "vm-ssh-key-$PID.key"   # 每個視窗各用一份，同時開兩個 vm.bat 也不會互相刪掉
    if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value   # 用 SID，Microsoft／公司帳號也適用
    & icacls $dst /inheritance:r /grant:r "*$($sid):F" | Out-Null
    $Script:KeyCopy = $dst
    if (-not $Script:Cleaner) {
        # 保險：就算直接按 X 關掉視窗，背景小程式也會在這個視窗結束後刪掉金鑰複本
        $q = $dst -replace "'", "''"     # 路徑裡有 ' 也不會壞
        $cmd = "Wait-Process -Id $PID -ErrorAction SilentlyContinue; Remove-Item -LiteralPath '$q' -Force -ErrorAction SilentlyContinue"
        $enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
        Start-Process powershell -WindowStyle Hidden -ArgumentList "-NoProfile -EncodedCommand $enc" | Out-Null
        $Script:Cleaner = $true
    }
    return $true
}

function Drop-Key {
    if ($Script:KeyCopy) {
        Remove-Item -LiteralPath $Script:KeyCopy -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $Script:KeyCopy) { Say "無法刪除 $($Script:KeyCopy)，請手動刪除" Yellow }
        $Script:KeyCopy = $null
    }
}

function Target { "$($Conf.user)@$($Conf.host)" }

function SshOpts {
    @('-i', $Script:KeyCopy, '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=accept-new',
      '-o', 'ServerAliveInterval=30', '-o', 'ConnectTimeout=15')
}

function Explain-Rc([int]$rc) {
    if ($rc -eq 255) {
        Say '連不上 VM：確認 IP 正確（主選單選 5）、VM 已開機、Oracle 安全清單有開 22。' Yellow
        Say '畫面上有 REMOTE HOST IDENTIFICATION HAS CHANGED：VM 重建過，選 3 初始化會自動處理。' Yellow
        Say '有 Permission denied：金鑰或帳號不對（選 5 檢查）。' Yellow
    } elseif ($rc -eq 127 -or $rc -eq 2) {
        Say 'VM 上還沒有 vm.py：主選單選 3 初始化新 VM。' Yellow
    } elseif ($rc -ne 0) {
        Say "結束代碼 $rc" Yellow
    }
}

# ───────── 上傳 ─────────

function Pick-Files([string]$kind, [string]$target = '') {
    Add-Type -AssemblyName System.Windows.Forms
    $owner = New-Object System.Windows.Forms.Form
    $owner.TopMost = $true
    $owner.ShowInTaskbar = $false
    try {
        $local = if ($target) { Join-Path $WebLocal $target } else { '' }
        if ($kind -eq 'web' -and $local -and (Test-AppDir $local)) {
            Say "vm.bat 旁邊有這個網站程式：$local"
            if (Ask-YesNo '上傳這個資料夾嗎？（n = 另外選）' $true) { $local; return }
        }
        if ($kind -eq 'web') {
            Say '網站檔案要選：  1 壓縮檔（.zip）   2 資料夾（網頁要有 index.html，網站程式要有 install.sh）'
            $w = (Read-Host '輸入 1 或 2 [2]').Trim()
            if ($w -ne '1') {
                $d = New-Object System.Windows.Forms.FolderBrowserDialog
                $d.Description = '選擇網頁資料夾（有 index.html）或網站程式資料夾（有 install.sh）'
                if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }
                return
            }
        }
        if ($kind -eq 'world') {
            Say '地圖要選：  1 壓縮檔（.zip、.7z、.rar、.tar.gz）   2 資料夾（例如 .minecraft\saves 裡的世界）'
            $w = (Read-Host '輸入 1 或 2 [2]').Trim()
            if ($w -ne '1') {
                $d = New-Object System.Windows.Forms.FolderBrowserDialog
                $d.Description = '選擇地圖資料夾（裡面要有 level.dat）'
                $saves = Join-Path $env:APPDATA '.minecraft\saves'
                if (Test-Path -LiteralPath $saves) { $d.SelectedPath = $saves }
                if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }
                return
            }
        }
        $d = New-Object System.Windows.Forms.OpenFileDialog
        switch ($kind) {
            'pack'  { $d.Title = '選擇整合包'; $d.Filter = '整合包 (*.zip;*.mrpack;*.7z;*.rar)|*.zip;*.mrpack;*.7z;*.rar|所有檔案 (*.*)|*.*' }
            'world' { $d.Title = '選擇地圖壓縮檔'; $d.Filter = '地圖 (*.zip;*.7z;*.rar;*.tar.gz;*.tgz)|*.zip;*.7z;*.rar;*.tar.gz;*.tgz|所有檔案 (*.*)|*.*' }
            'mods'  { $d.Title = '選擇模組（可以多選）'; $d.Filter = '模組 (*.jar)|*.jar'; $d.Multiselect = $true }
            'web'   { $d.Title = '選擇網站壓縮檔'; $d.Filter = '壓縮檔 (*.zip;*.7z;*.rar;*.tar.gz;*.tgz)|*.zip;*.7z;*.rar;*.tar.gz;*.tgz' }
        }
        if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $d.FileNames }
    } finally {
        $owner.Dispose()
    }
}

function Ask-Kind([string]$title) {
    Say $title
    Say '  1 整合包（zip、mrpack、7z、rar）→ ~/server-inbox'
    Say '  2 地圖（world 資料夾、zip、7z、rar、tar.gz）→ ~/world-inbox'
    Say '  3 模組（.jar）→ ~/mods-inbox'
    Say '  4 網站檔案（網頁或網站程式的資料夾、zip）→ ~/web-inbox，再放進 ~/web/<名稱>'
    $v = (Read-Host '輸入 1～4（其他 = 取消）').Trim()
    switch ($v) { '1' { 'pack' } '2' { 'world' } '3' { 'mods' } '4' { 'web' } }
}

# ───────── 網站檔案 ─────────

# 資料夾裡有 install.sh = 網站程式（資料夾名稱就是網站名稱）
function Test-AppDir([string]$d) {
    return (Test-Path -LiteralPath (Join-Path $d 'install.sh') -PathType Leaf)
}

# vm.bat 旁邊 web 資料夾裡的網站程式
function Local-Apps {
    if (-not (Test-Path -LiteralPath $WebLocal -PathType Container)) { return @() }
    return @(Get-ChildItem -LiteralPath $WebLocal -Directory | Where-Object { Test-AppDir $_.FullName } | ForEach-Object { $_.FullName })
}

function Zip-Names([string]$p) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [IO.Compression.ZipFile]::OpenRead($p)
    try { return @($z.Entries | ForEach-Object { $_.FullName }) } finally { $z.Dispose() }
}

# zip 裡只有一個資料夾、它裡面有 install.sh = 網站程式；回傳資料夾名稱
function App-ZipName([string]$p) {
    if (-not $p.ToLower().EndsWith('.zip')) { return '' }
    try {
        $names = @(Zip-Names $p | ForEach-Object { $_.Replace('\', '/') } | Where-Object { $_ -ne '' })
        $tops = @($names | ForEach-Object { $_.Split('/')[0] } | Sort-Object -Unique)
        if ($tops.Count -eq 1 -and ($names -contains "$($tops[0])/install.sh")) { return $tops[0] }
    } catch {}
    return ''
}

function Test-AppZip([string]$p) { return [bool](App-ZipName $p) }

# 網站程式傳到 ~/web-inbox/<名稱>，vm 再放進 ~/web/<名稱>：只傳內容有變的檔案，
# 另附完整檔案清單 .vm-files，電腦上刪掉的檔案 VM 上也會刪掉
function Send-App([string]$path) {
    $Script:Sent = $false
    $tmp = $null
    try {
        $dir = $path
        if ($path.ToLower().EndsWith('.zip')) {
            $top = App-ZipName $path
            if (-not $top) { Say "$path：zip 裡要只有一個資料夾，install.sh 放在它裡面（資料夾名稱就是網站名稱）" Red; $Script:UploadFailed = $true; return }
            $tmp = Join-Path $env:TEMP ('vm-unzip-' + [guid]::NewGuid().ToString('N'))
            Expand-Archive -LiteralPath $path -DestinationPath $tmp -Force
            $dir = Join-Path $tmp $top
        }
        $name = Split-Path -Leaf $dir
        if ($name -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$') {
            Say "資料夾名稱「$name」就是網站名稱，只能用英文、數字、- 和 _" Red; $Script:UploadFailed = $true; return
        }
        if (-not (Use-Key)) { $Script:UploadFailed = $true; return }
        $o = SshOpts
        # 已經是靜態網站的資料夾：整個上傳（vm 會整個換掉網頁）。比對時只看上次從電腦傳過的檔案（VM 自己產生的不算）
        $lines = @(& ssh -n @o (Target) "grep -qs '^[[:space:]]*root \*' /etc/caddy/$name.caddy && echo STATIC; cd ~/web/$name 2>/dev/null && if [ -s ~/.vm-web-files/$name ]; then tr '\n' '\0' < ~/.vm-web-files/$name | xargs -0 -r sha256sum -- 2>/dev/null; else find . -type f -exec sha256sum {} + 2>/dev/null; fi; true")
        if ($LASTEXITCODE -ne 0) { Explain-Rc $LASTEXITCODE; $Script:UploadFailed = $true; return }
        $static = $lines -contains 'STATIC'
        $remote = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([StringComparer]::Ordinal)
        if (-not $static) {
            foreach ($l in $lines) { if ($l -match '^([0-9a-f]{64})\s+\*?(\./)?(.+)$') { $remote[$matches[3]] = $matches[1] } }
        }
        $root = (Get-Item -LiteralPath $dir).FullName.TrimEnd('\')
        $all = @(Get-ChildItem -LiteralPath $dir -File -Recurse -Force | Where-Object { $_.FullName -notmatch '\\\.git(\\|$)' })
        $rels = @($all | ForEach-Object { $_.FullName.Substring($root.Length + 1).Replace('\', '/') })
        $send = @()
        for ($i = 0; $i -lt $all.Count; $i++) {
            $h = (Get-FileHash -LiteralPath $all[$i].FullName -Algorithm SHA256).Hash.ToLower()
            $r = $null
            if (-not $remote.TryGetValue($rels[$i], [ref]$r) -or $r -ne $h) { $send += $i }
        }
        $gone = @($remote.Keys | Where-Object { $rels -cnotcontains $_ })
        $Script:AppNames += @($name)
        if ($send.Count -eq 0 -and $gone.Count -eq 0) {
            Say "VM 上的 $name 已經是這個版本，不用上傳。" Green
            $Script:Sent = $true
            return
        }
        # 有變動的檔案照原本的資料夾結構複製一份，加上完整清單，再整個資料夾傳上去
        if (-not $tmp) { $tmp = Join-Path $env:TEMP ('vm-up-' + [guid]::NewGuid().ToString('N')) }
        $stage = Join-Path $tmp ('.vmup\' + $name)
        [void](New-Item -ItemType Directory -Force -Path $stage)
        foreach ($i in $send) {
            $dest = Join-Path $stage $rels[$i].Replace('/', '\')
            [void](New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest))
            Copy-Item -LiteralPath $all[$i].FullName -Destination $dest
        }
        [IO.File]::WriteAllText((Join-Path $stage '.vm-files'), (($rels -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
        Say "上傳 $name → ~/web-inbox/$name/（變動 $($send.Count) 個、刪除 $($gone.Count) 個檔案）" Cyan
        & ssh -n @o (Target) "rm -rf ~/web-inbox/$name && mkdir -p ~/web-inbox"
        if ($LASTEXITCODE -ne 0) { Explain-Rc $LASTEXITCODE; $Script:UploadFailed = $true; return }
        $a = @() + $o + @('-r', $stage, "$(Target):web-inbox/")
        & scp @a
        if ($LASTEXITCODE -eq 0) { Say '上傳完成' Green; $Script:Sent = $true }
        else { Say "上傳失敗（代碼 $LASTEXITCODE）" Red; $Script:UploadFailed = $true }
    } catch {
        Say "$path 處理失敗：$($_.Exception.Message)" Red
        $Script:UploadFailed = $true
    } finally {
        if ($tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
    }
}

# 上傳完 $Script:Sent = $true（不用回傳值，以免 scp 的進度條被吃掉）
function Send-Files([string]$kind, [string[]]$paths) {
    $Script:Sent = $false
    if (-not $paths -or $paths.Count -eq 0) { Say '沒有選任何檔案。' Yellow; return }
    $apps = $false
    if ($kind -eq 'web') {
        $list = @($paths | Where-Object { (Test-AppDir $_) -or (Test-AppZip $_) })
        $paths = @($paths | Where-Object { $list -notcontains $_ })
        $Script:AppNames = @()
        foreach ($p in $list) { Send-App $p; if ($Script:Sent) { $apps = $true } }
        if ($Script:AppNames.Count -gt 0 -and (Use-Key)) {
            # 告訴 vm 這次傳了哪些網站程式（沒有變動的也算，vm 會問要不要更新）
            $o = SshOpts
            & ssh -n @o (Target) ("printf '%s\n' " + ($Script:AppNames -join ' ') + ' > ~/.vm-upload-target')
        }
        $Script:Sent = $apps
        if ($paths.Count -eq 0) { return }
    }
    if (-not (Use-Key)) { return }
    $dest = $Dirs[$kind]
    Say ''
    Say "上傳$($Labels[$kind]) → ~/$dest/" Cyan
    foreach ($p in $paths) { Say "  $p" }
    $o = SshOpts
    $prep = "mkdir -p ~/$dest"
    if ($kind -eq 'web') {   # 同名的舊上傳先刪掉，免得電腦上刪掉的檔案還留著
        foreach ($p in $paths) { $prep += " && rm -rf ~/$dest/'" + (Split-Path -Leaf $p).Replace("'", "'\''") + "'" }
    }
    & ssh -n @o (Target) $prep
    if ($LASTEXITCODE -ne 0) { Explain-Rc $LASTEXITCODE; return }
    $a = @() + $o + @('-r') + $paths + @("$(Target):$dest/")
    & scp @a
    if ($LASTEXITCODE -eq 0) {
        Say '上傳完成' Green
        $Script:Sent = $true
    } else {
        Say "上傳失敗（代碼 $LASTEXITCODE）" Red
        $Script:UploadFailed = $true
        $Script:Sent = $apps
    }
}

# 拖到 vm.bat 上的檔案：自動判斷是整合包、地圖還是模組
function Get-Kind([string]$p) {
    if (Test-Path -LiteralPath $p -PathType Container) {
        if (Test-AppDir $p) { return 'web' }
        $hit = Get-ChildItem -LiteralPath $p -Filter 'level.dat' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return 'world' }
        if (Test-Path -LiteralPath (Join-Path $p 'index.html') -PathType Leaf) { return 'web' }
        return ''
    }
    $n = $p.ToLower()
    if ($n.EndsWith('.jar')) { return 'mods' }
    if ($n.EndsWith('.mrpack')) { return 'pack' }
    if ($n.EndsWith('.7z') -or $n.EndsWith('.rar')) { return '' }   # 看不到內容：問使用者
    if ($n.EndsWith('.tar.gz') -or $n.EndsWith('.tgz')) { return 'world' }
    if ($n.EndsWith('.zip')) {
        try {
            if (Test-AppZip $p) { return 'web' }
            $names = Zip-Names $p
            $isWorld = $names | Where-Object { $_ -match '(^|[/\\])level\.dat$' } | Select-Object -First 1
            # 最上層（或第一層資料夾）有 index.html、又沒有 Minecraft 的東西 = 網頁（網頁也常有 manifest.json）
            $isSite = $names | Where-Object { $_ -match '^([^/\\]+[/\\])?index\.html$' } | Select-Object -First 1
            $isMc = $names | Where-Object { $_ -match '(^|[/\\])(mods[/\\]|run\.sh$|level\.dat$|modrinth\.index\.json$)' } | Select-Object -First 1
            if ($isSite -and -not $isMc) { return 'web' }
            $isPack = $names | Where-Object { $_ -match '(^|[/\\])mods[/\\]|(^|[/\\])run\.sh$|installer.*\.jar$|(^|[/\\])(manifest|modrinth\.index)\.json$|(^|[/\\])versions[/\\]' } | Select-Object -First 1
            if ($isWorld -and -not $isPack) { return 'world' }
            return 'pack'
        } catch { return 'pack' }
    }
    return ''
}

function Upload-Dropped([string[]]$paths) {
    $groups = @{ pack = @(); world = @(); mods = @(); web = @() }
    foreach ($p in $paths) {
        $k = Get-Kind $p
        if (-not $k) { $k = Ask-Kind "這是什麼？$p" }
        if ($k) { $groups[$k] += $p } else { Say "略過 $p" Yellow }
    }
    $Script:LastKind = ''
    $sentKinds = @()
    if ($paths.Count -gt 0 -and (Use-Key)) {
        $o = SshOpts
        & ssh -n @o (Target) 'rm -f ~/.vm-upload-target'   # 拖進來的檔案沒有指定對象：讓 vm 問要放到哪裡
    }
    foreach ($k in @('web', 'pack', 'world', 'mods')) {
        if ($groups[$k].Count -eq 0) { continue }
        Send-Files $k $groups[$k]
        if ($Script:Sent) { $sentKinds += $k; if (-not $Script:LastKind) { $Script:LastKind = $k } }
    }
    if ($sentKinds.Count -gt 1) {
        Say "接著會先處理$($Labels[$Script:LastKind])；其他上傳的檔案之後在 vm 按 u 處理。" Yellow
    }
}

# ───────── 下載 ─────────

# 把 ~/.vm-download 的檔案存到選的資料夾，成功後從 VM 刪除
function Receive-Files {
    if (-not (Use-Key)) { Wait-Enter; return }
    $o = SshOpts
    $names = @(& ssh -n @o (Target) 'ls -1 ~/.vm-download 2>/dev/null; true' | Where-Object { $_ -match '^[A-Za-z0-9][A-Za-z0-9_.-]*$' })
    if ($names.Count -eq 0) { Say 'VM 上沒有要下載的檔案。' Yellow; Wait-Enter; return }
    Say "選擇要把 $($names -join '、') 存到哪裡…（視窗可能在其他視窗後面）" Cyan
    Add-Type -AssemblyName System.Windows.Forms
    $owner = New-Object System.Windows.Forms.Form
    $owner.TopMost = $true
    $owner.ShowInTaskbar = $false
    try {
        $d = New-Object System.Windows.Forms.FolderBrowserDialog
        $d.Description = '選擇設定檔要存到哪個資料夾'
        $down = Join-Path $env:USERPROFILE 'Downloads'
        if (Test-Path -LiteralPath $down) { $d.SelectedPath = $down }
        if ($d.ShowDialog($owner) -ne [System.Windows.Forms.DialogResult]::OK) { Say '已取消，檔案還在 VM 上。' Yellow; return }
        $dir = $d.SelectedPath
    } finally {
        $owner.Dispose()
    }
    foreach ($n in $names) {
        $dest = Join-Path $dir $n
        if ((Test-Path -LiteralPath $dest) -and -not (Ask-YesNo "$dest 已經存在，要覆蓋嗎？" $false)) { continue }
        & scp @o "$(Target):.vm-download/$n" $dest
        if ($LASTEXITCODE -eq 0) {
            & ssh -n @o (Target) "rm -f ~/.vm-download/$n"
            Say "已存到 $dest" Green
        } else { Say "下載失敗（代碼 $LASTEXITCODE），檔案還在 VM 上" Red }
    }
    Say '設定檔含私密金鑰：在 VPN 程式匯入後請刪除，不要傳給別人。' Yellow
    Wait-Enter
}

# ───────── vm ─────────

# 開 vm；vm 要求上傳時開選檔案視窗，傳完再開回 vm 並直接進入下一步
function Start-Vm([string]$after = '', [string]$first = '') {
    $Script:VmRc = 0
    while ($true) {
        if (-not (Use-Key)) { $Script:VmRc = 1; return }
        if ($first) {
            $cmd = $first
            $first = ''
        } else {
            $cmd = 'python3 ~/vm.py --bat'
            if ($after) { $cmd += " --after $after" }
        }
        $o = SshOpts
        & ssh -t @o (Target) $cmd
        $rc = $LASTEXITCODE
        if ($rc -eq $DownloadCode) { $after = ''; Receive-Files; continue }
        $kind = ''
        foreach ($k in $Codes.Keys) { if ($Codes[$k] -eq $rc) { $kind = $k } }
        if (-not $kind) { $Script:VmRc = $rc; return }
        $after = ''
        $target = ''
        if ($kind -eq 'web') { $target = ((& ssh -n @o (Target) 'cat ~/.vm-upload-target 2>/dev/null; true') | Out-String).Trim() }
        Say "選擇要上傳的$($Labels[$kind])…（視窗可能在其他視窗後面）" Cyan
        $files = @(Pick-Files $kind $target)
        if ($files.Count -gt 0) {
            Send-Files $kind $files
            if ($Script:Sent) { $after = $kind } else { Wait-Enter }
        }
    }
}

function Init-VM([bool]$fresh) {
    $vmpy = Join-Path $Here 'vm.py'
    $bot = Join-Path $Here 'bot.py'
    if (-not (Test-Path -LiteralPath $vmpy)) { Say "找不到 $vmpy：vm.py 要和 vm.bat 放在一起" Red; Wait-Enter; return }
    if (-not (Test-Path -LiteralPath $bot)) { Say "找不到 bot.py，這次不會安裝 Discord 機器人" Yellow }
    if (-not (Use-Key)) { Wait-Enter; return }
    if ($fresh) {
        # 新 VM 可能沿用舊 IP：清掉這台電腦記住的舊主機指紋，免得 ssh 拒絕連線
        & ssh-keygen -R $Conf.host 2>&1 | Out-Null
    }
    $o = SshOpts
    Say "連線到 $(Target)…" Cyan
    $okConn = $false
    for ($i = 1; $i -le 12; $i++) {
        $msg = (& ssh -n @o -o BatchMode=yes (Target) 'true' 2>&1 | Out-String)
        if ($LASTEXITCODE -eq 0) { $okConn = $true; break }
        if ($msg -match 'Permission denied') {
            Say 'VM 拒絕登入（Permission denied）：金鑰或帳號不對。建 VM 時要貼這把金鑰的公開金鑰；選 5 可以改帳號和金鑰。' Red
            Wait-Enter; return
        }
        Say "還連不上（第 $i 次），VM 剛建立時要等 1～2 分鐘開機，10 秒後重試…（Ctrl+C 取消）" Yellow
        Start-Sleep -Seconds 10
    }
    if (-not $okConn) { Explain-Rc 255; Wait-Enter; return }
    & ssh -n @o (Target) 'mkdir -p ~/discord-bots/mc-discord-bot && (command -v python3 >/dev/null || (sudo apt-get update -q && sudo apt-get install -y -q python3))'
    Say '上傳 vm.py…' Cyan
    & scp @o $vmpy "$(Target):vm.py"
    if ($LASTEXITCODE -ne 0) { Say '上傳失敗' Red; Wait-Enter; return }
    if (Test-Path -LiteralPath $bot) {
        Say '上傳 bot.py…' Cyan
        & scp @o $bot "$(Target):discord-bots/mc-discord-bot/bot.py"
        if ($LASTEXITCODE -ne 0) { Say 'bot.py 上傳失敗' Red; Wait-Enter; return }
    }
    $apps = Local-Apps
    if ($apps.Count -eq 0) { Say "$WebLocal 裡沒有網站程式和 VPN（附 install.sh 的資料夾），這次不處理" Yellow }
    foreach ($d in $apps) {
        Send-App $d
        if (-not $Script:Sent) { Wait-Enter; return }
    }
    if ($fresh) {
        Start-Vm -first 'python3 ~/vm.py --setup --bat'
        Explain-Rc $Script:VmRc
        if ($Script:VmRc -ne 0) { Wait-Enter }
    } else {
        $cmd = 'python3 ~/vm.py --isolate; if systemctl is-enabled --quiet mc-discord-bot 2>/dev/null; then sudo systemctl restart mc-discord-bot && echo 已重開 Discord 機器人; fi'
        if ($apps.Count -gt 0) { $cmd += '; python3 ~/vm.py --web-update' }   # 有新版還沒套用的都會更新
        & ssh -n @o (Target) ($cmd + '; echo; echo 更新完成')
        Wait-Enter
    }
}

# ───────── 主程式 ─────────

if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    Say '找不到 ssh：設定 → 應用程式 → 選用功能 → 新增「OpenSSH 用戶端」' Red
    exit 1
}

$Conf = Read-Conf
if (-not $Conf.host) {
    Say '第一次使用：先設定要連哪一台 VM（之後存在 vm.conf，不用再輸入）。' Cyan
    $Conf = Edit-Conf $Conf
}

# 檔案拖到 vm.bat 上：直接上傳，傳完開 vm 接著處理
$dropped = @()
if ($env:VMARGS) {
    foreach ($m in [regex]::Matches($env:VMARGS, '"([^"]+)"|(\S+)')) {
        $v = if ($m.Groups[1].Success) { $m.Groups[1].Value } else { $m.Groups[2].Value }
        if (Test-Path -LiteralPath $v) { $dropped += $v }
    }
}
if ($dropped.Count -gt 0) {
    Upload-Dropped $dropped
    if ($Script:LastKind -and (Ask-YesNo '要開啟 vm 接著處理嗎？' $true)) {
        Start-Vm -after $Script:LastKind
        Explain-Rc $Script:VmRc
    }
    Drop-Key
    if ($Script:VmRc -or $Script:UploadFailed -or -not $Script:LastKind) { Wait-Enter }
    exit 0
}

while ($true) {
    Say ''
    Say "Oracle VM 控制面板 · $(Target)" Cyan
    Say '  1  開啟 vm 管理終端（直接按 Enter）'
    Say '  2  上傳檔案（整合包、地圖、模組 .jar、網站；也可以把檔案拖到 vm.bat 上）'
    Say '  3  初始化新 VM（安裝環境、Discord 機器人、排程、網站、VPN）'
    Say '  4  更新 VM 上的 vm.py、bot.py、網站程式與 VPN（vm.bat 旁的 web 資料夾）'
    Say '  5  變更連線設定（IP、帳號、金鑰）'
    Say '  6  SSH 命令列'
    Say '  q  離開'
    $c = (Read-Host '選擇').Trim().ToLower()
    if ($c -eq '' -or $c -eq '1') {
        Start-Vm
        if ($Script:VmRc -eq 0) { Drop-Key; exit 0 }
        Explain-Rc $Script:VmRc
    } elseif ($c -eq '2') {
        $k = Ask-Kind '要上傳什麼？'
        if ($k) {
            $files = @(Pick-Files $k)
            if ($files.Count -gt 0 -and (Use-Key)) { $o = SshOpts; & ssh -n @o (Target) 'rm -f ~/.vm-upload-target' }
            Send-Files $k $files
            if ($Script:Sent -and (Ask-YesNo '要開啟 vm 接著處理嗎？' $true)) {
                Start-Vm -after $k
                if ($Script:VmRc -eq 0) { Drop-Key; exit 0 }
                Explain-Rc $Script:VmRc
            }
        }
    } elseif ($c -eq '3') {
        Say ''
        Say '初始化會在 VM 上安裝 Java、screen 等套件，設定防火牆、Discord 機器人和自動排程。' Cyan
        Say '過程中會問：Java 版本、遊戲連接埠、白名單／管理員、Discord Token、頻道 ID、管理員 ID，最後可選擇安裝網站和 VPN。'
        Say '已經在用的 VM 也可以再跑一次：做過的步驟會跳過，不會動到伺服器和地圖。'
        if (Ask-YesNo "要初始化 $(Target) 嗎？" $true) { Init-VM $true }
    } elseif ($c -eq '4') {
        Init-VM $false
    } elseif ($c -eq '5') {
        Drop-Key
        $Conf = Edit-Conf $Conf
    } elseif ($c -eq '6') {
        if (Use-Key) {
            $o = SshOpts
            & ssh @o (Target)
        }
    } elseif ($c -eq 'q') {
        Drop-Key
        exit 0
    }
}