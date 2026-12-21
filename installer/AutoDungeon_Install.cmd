<# : batch portion
@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -Command "$f='%~f0'; iex ((Get-Content -LiteralPath $f -Encoding UTF8) -join [char]10)"
exit /b
#>
# ---------------------------------------------------------------------------
# 오토던전 설치 창
#  1. 스텔라 런처 설정(%APPDATA%\stellar-launcher\settings.json)에서 연결된 게임을 읽어 고르게 한다
#  2. GitHub 최신 Release 의 AutoDungeon.zip 을 받는다 (실패하면 이 파일 옆의 AutoDungeon.zip)
#  3. 임시 폴더에 풀고 bpsr_runner.install 을 고른 게임으로 돌린다
#     (공용 폴더 %LOCALAPPDATA%\BPSR_AutoDungeon 에 설치, 예전 오토던전 옮기기, 플러그인 연결)
# 배경 그림은 tools/make_installer.py 가 아래 __BACKGROUND__ 자리에 넣는다.
# 이 파일은 CRLF 여야 한다 (.gitattributes).
# ---------------------------------------------------------------------------
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.Windows.Forms.Application]::EnableVisualStyles()
$Repo = 'Atriel1999/BPSR_AutoDungeon'
$UA = 'BPSR-AutoDungeon-Installer'
$BgB64 = '__BACKGROUND__'
$W = 720; $H = 480

function C([int]$a, [int]$r, [int]$g, [int]$b) { [System.Drawing.Color]::FromArgb($a, $r, $g, $b) }
function F([float]$size, [string]$style = 'Regular') { New-Object System.Drawing.Font('Malgun Gothic', $size, [System.Drawing.FontStyle]::$style) }
function Ui { [System.Windows.Forms.Application]::DoEvents() }
function RoundPath([int]$x, [int]$y, [int]$w, [int]$h, [int]$r) {
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = $r * 2
    $p.AddArc($x, $y, $d, $d, 180, 90); $p.AddArc($x + $w - $d - 1, $y, $d, $d, 270, 90)
    $p.AddArc($x + $w - $d - 1, $y + $h - $d - 1, $d, $d, 0, 90); $p.AddArc($x, $y + $h - $d - 1, $d, $d, 90, 90)
    $p.CloseFigure(); return $p
}
function NewLabel([string]$text, [int]$x, [int]$y, [int]$w, [int]$h, $font, $color) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $text; $l.Location = New-Object System.Drawing.Point($x, $y); $l.Size = New-Object System.Drawing.Size($w, $h)
    $l.Font = $font; $l.ForeColor = $color; $l.BackColor = [System.Drawing.Color]::Transparent
    return $l
}

# --- 배경: 사진 + 어두운 막 (글씨가 잘 보이게) ----------------------------------
$bg = New-Object System.Drawing.Bitmap($W, $H)
$gr = [System.Drawing.Graphics]::FromImage($bg)
$gr.SmoothingMode = 'AntiAlias'
try {
    $ms = New-Object System.IO.MemoryStream(, [Convert]::FromBase64String($BgB64))
    $photo = [System.Drawing.Image]::FromStream($ms)
    $gr.DrawImage($photo, 0, 0, $W, $H)
} catch {
    $gr.Clear((C 255 30 60 110))
}
$gr.FillRectangle((New-Object System.Drawing.SolidBrush((C 120 8 12 24))), 0, 0, $W, $H)
$grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush((New-Object System.Drawing.Point(0, 140)), (New-Object System.Drawing.Point(0, $H)), (C 0 8 12 24), (C 200 8 12 24))
$gr.FillRectangle($grad, 0, 140, $W, $H - 140)
$gr.DrawPath((New-Object System.Drawing.Pen((C 90 255 255 255), 1)), (RoundPath 0 0 $W $H 14))
$gr.Dispose()

# --- 창 (테두리 없이, 둥근 모서리) ------------------------------------------------
$form = New-Object System.Windows.Forms.Form
$form.FormBorderStyle = 'None'; $form.StartPosition = 'CenterScreen'
$form.ClientSize = New-Object System.Drawing.Size($W, $H)
$form.BackgroundImage = $bg; $form.Text = '오토던전 설치'; $form.ShowInTaskbar = $true
$form.Region = New-Object System.Drawing.Region((RoundPath 0 0 $W $H 14))
$form.GetType().GetProperty('DoubleBuffered', [Reflection.BindingFlags]'NonPublic,Instance').SetValue($form, $true)

# 위 막대: 반투명, 끌어서 옮기기, – □ ×
$bar = New-Object System.Windows.Forms.Panel
$bar.Location = New-Object System.Drawing.Point(0, 0); $bar.Size = New-Object System.Drawing.Size($W, 38)
$bar.BackColor = (C 110 10 14 26)
$barTitle = NewLabel '  오토던전 설치' 6 0 300 38 (F 9.5) (C 235 255 255 255)
$barTitle.TextAlign = 'MiddleLeft'
$script:drag = $null
$startDrag = { param($s, $e) if ($e.Button -eq 'Left') { $script:drag = New-Object System.Drawing.Point($e.X, $e.Y) } }
$doDrag = { param($s, $e) if ($script:drag -and $e.Button -eq 'Left') {
        $form.Location = New-Object System.Drawing.Point(($form.Left + $e.X - $script:drag.X), ($form.Top + $e.Y - $script:drag.Y)) } }
$endDrag = { $script:drag = $null }
foreach ($c in @($bar, $barTitle)) { $c.Add_MouseDown($startDrag); $c.Add_MouseMove($doDrag); $c.Add_MouseUp($endDrag) }
function BarButton([string]$text, [int]$x, $hover, [bool]$enabled) {
    $b = NewLabel $text $x 0 46 38 (F 11) (C ($(if ($enabled) { 235 } else { 90 })) 255 255 255)
    $b.TextAlign = 'MiddleCenter'
    if ($enabled) {
        $b.Add_MouseEnter({ $this.BackColor = $this.Tag })
        $b.Add_MouseLeave({ $this.BackColor = [System.Drawing.Color]::Transparent })
        $b.Tag = $hover
    }
    return $b
}
$bMin = BarButton '–' ($W - 138) (C 60 255 255 255) $true
$bMax = BarButton '□' ($W - 92) (C 60 255 255 255) $false
$bClose = BarButton '✕' ($W - 46) (C 220 196 43 28) $true
$bMin.Add_Click({ $form.WindowState = 'Minimized' })
$bClose.Add_Click({ if (-not $script:busy) { $form.Close() } })
$bar.Controls.AddRange(@($barTitle, $bMin, $bMax, $bClose))

# 제목
$title = NewLabel '오토던전' 34 58 400 52 (F 26 'Bold') (C 255 255 255 255)
$sub = NewLabel '길드 웨이포인트 저장소 · 자동 업데이트' 38 110 600 22 (F 10) (C 220 225 235 255)
$verLbl = NewLabel '최신 버전 확인 중...' 38 132 600 22 (F 9) (C 200 200 215 240)

# 가운데 카드 (반투명)
$card = New-Object System.Windows.Forms.Panel
$card.Location = New-Object System.Drawing.Point(32, 168); $card.Size = New-Object System.Drawing.Size(656, 206)
$card.BackColor = (C 150 10 14 28)
$cardHead = NewLabel '설치할 게임' 16 12 400 22 (F 10 'Bold') (C 255 255 255 255)
$card.Controls.Add($cardHead)
$logLbl = NewLabel '' 16 40 624 156 (F 9) (C 230 230 236 250)
$logLbl.Visible = $false
$card.Controls.Add($logLbl)

# 진행 막대
$track = New-Object System.Windows.Forms.Panel
$track.Location = New-Object System.Drawing.Point(32, 390); $track.Size = New-Object System.Drawing.Size(656, 6)
$track.BackColor = (C 70 255 255 255)
$fill = New-Object System.Windows.Forms.Panel
$fill.Location = New-Object System.Drawing.Point(0, 0); $fill.Size = New-Object System.Drawing.Size(0, 6)
$fill.BackColor = (C 255 92 170 255)
$track.Controls.Add($fill)
$status = NewLabel '' 32 402 470 40 (F 9) (C 230 235 240 255)
function SetProgress([double]$p, [string]$text) {
    $fill.Width = [int]([Math]::Max(0, [Math]::Min(1, $p)) * $track.Width)
    if ($text) { $status.Text = $text }
    Ui
}

# 버튼
function MainButton([string]$text, [int]$x, $color) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text; $b.Location = New-Object System.Drawing.Point($x, 424); $b.Size = New-Object System.Drawing.Size(84, 34)
    $b.FlatStyle = 'Flat'; $b.FlatAppearance.BorderSize = 0; $b.Font = (F 10 'Bold')
    $b.ForeColor = [System.Drawing.Color]::White; $b.BackColor = $color; $b.Cursor = 'Hand'
    return $b
}
$go = MainButton '설치' 512 (C 255 52 120 246)
$cancel = MainButton '닫기' 604 (C 255 70 76 92)
$cancel.Add_Click({ if (-not $script:busy) { $form.Close() } })

$form.Controls.AddRange(@($bar, $title, $sub, $verLbl, $card, $track, $status, $go, $cancel))

# --- 게임 목록 (스텔라 런처) -------------------------------------------------------
$clients = @(); $boxes = @()
$settings = Join-Path $env:APPDATA 'stellar-launcher\settings.json'
if (Test-Path -LiteralPath $settings) {
    try {
        $cfg = Get-Content -LiteralPath $settings -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($c in @($cfg.clients)) {
            $d = [string]$c.gameMiniDir
            if ([string]::IsNullOrWhiteSpace($d)) { continue }
            $d = $d.TrimEnd('\')
            if (-not (Test-Path -LiteralPath $d)) { continue }
            $plugins = Join-Path $d 'stellar\plugins'
            $agentCwd = ''
            try { $agentCwd = [string](Get-Content -LiteralPath (Join-Path $plugins 'botbridge\agent.json') -Raw -Encoding UTF8 | ConvertFrom-Json).cwd } catch { }
            $shared = Join-Path $env:LOCALAPPDATA 'BPSR_AutoDungeon'
            $clients += [pscustomobject]@{
                Now     = ($agentCwd -and ($agentCwd.TrimEnd('\') -eq $shared))
                Name    = $(if ($d -match 'steamapps') { 'Steam판' } else { '공식판' })
                Dir     = $d
                Stellar = (Test-Path -LiteralPath (Join-Path $d 'stellar'))
                Had     = ((Test-Path -LiteralPath (Join-Path $plugins 'botbridge\agent.json')) -or (Test-Path -LiteralPath (Join-Path $plugins 'AutoDungeon')))
            }
        }
    } catch { }
}
$y = 42
foreach ($c in $clients) {
    $cb = New-Object System.Windows.Forms.CheckBox
    $note = if (-not $c.Stellar) { '  (스텔라 없음)' } elseif ($c.Now) { '  (설치되어 있음 - 최신으로 바꿉니다)' } elseif ($c.Had) { '  (예전 오토던전 있음 - 옮겨서 바꿔 깝니다)' } else { '' }
    $cb.Text = "$($c.Name)$note"; $cb.Checked = [bool]$c.Stellar; $cb.Enabled = [bool]$c.Stellar
    $cb.Location = New-Object System.Drawing.Point(16, $y); $cb.Size = New-Object System.Drawing.Size(620, 24)
    $cb.Font = (F 10); $cb.ForeColor = [System.Drawing.Color]::White; $cb.BackColor = [System.Drawing.Color]::Transparent
    $path = NewLabel $c.Dir 36 ($y + 24) 600 18 (F 8) (C 170 220 225 240)
    $card.Controls.AddRange(@($cb, $path))
    $boxes += $cb
    $y += 50
}
if ($clients.Count -eq 0) {
    $card.Controls.Add((NewLabel "스텔라 런처에 연결된 게임을 찾지 못했어요.`n스텔라 런처를 설치하고 게임을 연결한 뒤 다시 실행해 주세요." 16 44 620 60 (F 10) (C 255 255 220 200)))
    $go.Enabled = $false
}

# --- 최신 버전 (창이 뜬 뒤에 묻는다) -------------------------------------------------
$script:asset = $null; $script:tag = ''
$form.Add_Shown({
        Ui
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $rel = Invoke-RestMethod -UseBasicParsing -Uri "https://api.github.com/repos/$Repo/releases/latest" -UserAgent $UA -TimeoutSec 15
            $script:asset = @($rel.assets) | Where-Object { $_.name -eq 'AutoDungeon.zip' } | Select-Object -First 1
            $script:tag = [string]$rel.tag_name
            if ($script:asset) { $verLbl.Text = "최신 $($script:tag) · 받을 크기 $([int]($script:asset.size / 1MB))MB" }
            else { $verLbl.Text = "최신 $($script:tag) (설치 파일 없음)" }
        } catch {
            $verLbl.Text = '최신 버전을 확인하지 못했어요 (이 파일 옆의 AutoDungeon.zip 을 씁니다)'
        }
        # for checking the look without a screen: save a picture of the window and close
        if ($env:BPSR_INSTALLER_TEST -eq 'install') { Start-Install }
        if ($env:BPSR_INSTALLER_SNAPSHOT) {
            Ui; $shot = New-Object System.Drawing.Bitmap($W, $H)
            $form.DrawToBitmap($shot, (New-Object System.Drawing.Rectangle(0, 0, $W, $H)))
            $shot.Save($env:BPSR_INSTALLER_SNAPSHOT); $form.Close()
        }
    })

# --- 설치 ----------------------------------------------------------------------------
$script:busy = $false
function ShowLog([string[]]$lines) {
    # keep the short lines people care about (steps and results), not paths or tool chatter
    $keep = @($lines | Where-Object { $_.Trim() -and $_ -notmatch '파이썬|봇 프로그램|게임 폴더:|설치할 곳|오토던전 설치$|^끝났습니다|^\s+[A-Za-z]:\\' } |
        ForEach-Object { $_.Trim() -replace '[A-Za-z]:\\[^:]*\\', '…\' })
    $logLbl.Text = (@($keep | Select-Object -Last 7) -join "`n")
}
function Start-Install {
    $chosen = @(); for ($i = 0; $i -lt $boxes.Count; $i++) { if ($boxes[$i].Checked) { $chosen += $clients[$i] } }
    if ($chosen.Count -eq 0) { $status.Text = '설치할 게임을 골라 주세요.'; return }
    # only the picked games must be closed (the other client may stay open)
    $on = @()
    if (-not $env:BPSR_INSTALLER_TEST) {
        foreach ($proc in @(Get-Process -Name 'StarASIA*' -ErrorAction SilentlyContinue)) {
            $exe = $null; try { $exe = $proc.Path } catch { }
            foreach ($c in $chosen) {
                if (-not $exe -or $exe.StartsWith($c.Dir + '\', [StringComparison]::OrdinalIgnoreCase)) { $on += $c.Name }
            }
        }
    }
    if ($on.Count) {
        $status.Text = "켜져 있는 게임이 있어요: $((@($on | Select-Object -Unique)) -join ', '). 그 게임을 끄고 [설치]를 다시 눌러 주세요."; return
    }
    $script:busy = $true; $go.Enabled = $false; $cancel.Enabled = $false
    foreach ($ctl in @($card.Controls)) { if ($ctl -ne $cardHead -and $ctl -ne $logLbl) { $ctl.Visible = $false } }
    $cardHead.Text = '진행'; $logLbl.Visible = $true
    $work = Join-Path $env:TEMP 'BPSR_AutoDungeon_setup'
    $zip = Join-Path $env:TEMP 'BPSR_AutoDungeon_setup.zip'
    $log = Join-Path $env:TEMP 'BPSR_AutoDungeon_setup.log'
    $ok = $false
    try {
        if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
        # 1) 받기
        $got = $false
        if ($script:asset -and -not $env:BPSR_INSTALLER_TEST) {
            try {
                $req = [Net.HttpWebRequest]::Create($script:asset.browser_download_url); $req.UserAgent = $UA
                $resp = $req.GetResponse(); $total = [double]$resp.ContentLength
                $in = $resp.GetResponseStream(); $out = [IO.File]::Create($zip)
                $buf = New-Object byte[] 262144; $done = 0.0; $tick = [Environment]::TickCount
                try {
                    while (($n = $in.Read($buf, 0, $buf.Length)) -gt 0) {
                        $out.Write($buf, 0, $n); $done += $n
                        if ([Environment]::TickCount - $tick -gt 100) {
                            $tick = [Environment]::TickCount
                            SetProgress (0.6 * $done / $total) ("받는 중... {0:0}MB / {1:0}MB" -f ($done / 1MB), ($total / 1MB))
                        }
                    }
                } finally { $out.Close(); $in.Close(); $resp.Close() }
                $got = $true
            } catch { ShowLog @("받지 못했어요: $($_.Exception.Message)") }
        }
        if (-not $got) {
            $local = Join-Path (Split-Path -Parent $f) 'AutoDungeon.zip'
            if (-not (Test-Path -LiteralPath $local)) { throw '설치 파일을 받지 못했어요. 인터넷을 확인하거나 Releases 의 AutoDungeon.zip 을 이 파일 옆에 두고 다시 실행해 주세요.' }
            Copy-Item -LiteralPath $local -Destination $zip -Force
        }
        # 2) 풀기
        $z = [IO.Compression.ZipFile]::OpenRead($zip)
        try {
            $all = @($z.Entries); $k = 0
            foreach ($e in $all) {
                $k++
                $dest = Join-Path $work ($e.FullName -replace '/', '\')
                if ($e.FullName.EndsWith('/')) { continue }
                [IO.Directory]::CreateDirectory((Split-Path -Parent $dest)) | Out-Null
                [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $dest, $true)
                if ($k % 40 -eq 0) { SetProgress (0.6 + 0.15 * $k / $all.Count) "푸는 중... $k / $($all.Count)" }
            }
        } finally { $z.Dispose() }
        # 3) 설치 (공용 폴더, 예전 오토던전 옮기기, 플러그인 연결)
        $root = Join-Path $work 'AutoDungeon'
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = Join-Path $root 'python\python.exe'
        $psi.Arguments = '-X utf8 -m bpsr_runner.install ' + (($chosen | ForEach-Object { '"' + $_.Dir + '"' }) -join ' ')
        $psi.WorkingDirectory = $root; $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
        $psi.EnvironmentVariables['BPSR_INSTALL_LOG'] = $log
        $p = [System.Diagnostics.Process]::Start($psi)
        $step = 0.75
        while (-not $p.HasExited) {
            Start-Sleep -Milliseconds 150
            try {
                $fs = New-Object IO.FileStream($log, 'Open', 'Read', 'ReadWrite')
                $sr = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8); $text = $sr.ReadToEnd(); $sr.Close()
                $lines = $text -split "`r?`n"; ShowLog $lines
                foreach ($m in [regex]::Matches($text, '\[(\d)/4\]')) { $step = 0.75 + 0.06 * [int]$m.Groups[1].Value }
                SetProgress $step '설치하는 중...'
            } catch { Ui }
        }
        if (Test-Path -LiteralPath $log) { ShowLog ([IO.File]::ReadAllText($log, [Text.Encoding]::UTF8) -split "`r?`n") }
        if ($p.ExitCode -eq 2) { throw '게임이 켜져 있어요. 게임을 완전히 끄고 [다시]를 눌러 주세요.' }
        if ($p.ExitCode -ne 0) { throw "설치 중 문제가 있었어요 (위 기록을 확인해 주세요)." }
        $ok = $true
        SetProgress 1 "설치가 끝났어요. 게임을 켜고 Stellar 메뉴에서 '오토던전'을 여세요."
        $go.Visible = $false; $cancel.BackColor = (C 255 52 120 246)
    } catch {
        SetProgress 0 $_.Exception.Message
        $status.ForeColor = (C 255 255 170 160)
    } finally {
        foreach ($t in @($work, $zip, $log)) { try { if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Recurse -Force } } catch { } }
        $script:busy = $false; $cancel.Enabled = $true
        if (-not $ok) { $go.Enabled = $true; $go.Text = '다시' }
    }
}
$go.Add_Click({ Start-Install })

[void]$form.ShowDialog()
