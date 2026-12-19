<#
  Glint Local AI - installer for the server that runs Glint InvoiceDesk and TallyPrime.

  Double-click Install.cmd to run this (it asks for administrator rights).

  What it does:
    1. Checks the computer and picks an AI model that fits (graphics card or RAM).
    2. Downloads Ollama, the program that runs the AI model.
    3. Downloads the AI model.
    4. Makes Ollama start automatically at boot, listening on this server only.
    5. Blocks every Ollama program from the internet.
    6. Checks the model loads and answers.

  InvoiceDesk finds it by itself (Settings > Local AI on this server). Bills are read on this
  server and never leave it. Internet is only needed while this script runs. Safe to run again:
  it keeps the downloaded model and updates the start-up settings.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "C:\GlintLocalAI",
    [string]$Model = "",
    [int]$CpuThreads = 4,
    [switch]$UpdateOllama,
    [switch]$NoInternetBlock,
    [switch]$SkipSelfTest
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch { }

function Step([string]$Text) { Write-Host ""; Write-Host "==> $Text" -ForegroundColor Cyan }
function Info([string]$Text) { Write-Host "    $Text" }
function Good([string]$Text) { Write-Host "    $Text" -ForegroundColor Green }
function Warn([string]$Text) { Write-Host "    $Text" -ForegroundColor Yellow }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-Download([string]$Url, [string]$Dest) {
    Info "Downloading $Url"
    for ($i = 1; $i -le 3; $i++) {
        try {
            Invoke-WebRequest -Uri $Url -OutFile $Dest -UseBasicParsing
            return
        } catch {
            if ($i -eq 3) { throw "Download failed after 3 tries: $Url`n$($_.Exception.Message)" }
            Warn "Download failed, trying again in 10 seconds..."
            Start-Sleep -Seconds 10
        }
    }
}

# HTTP to this server without any system proxy. Returns $null if nothing answers.
function Get-Local([string]$Url, [int]$TimeoutSec = 5) {
    $req = [System.Net.HttpWebRequest]::Create($Url)
    $req.Proxy = $null
    $req.Timeout = $TimeoutSec * 1000
    try { $resp = $req.GetResponse() } catch { return $null }
    $reader = New-Object System.IO.StreamReader($resp.GetResponseStream())
    $body = $reader.ReadToEnd()
    $reader.Close()
    $resp.Close()
    return $body
}

function Wait-Local([string]$Url, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Get-Local $Url) { return $true }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Write-Ascii([string]$Path, [string]$Text) {
    $Text = $Text -replace "`r?`n", "`r`n"
    [IO.File]::WriteAllText($Path, $Text, [Text.Encoding]::ASCII)
}

# ---------------------------------------------------------------------------

if (-not (Test-Admin)) {
    Write-Host "Please run Install.cmd, or open PowerShell with 'Run as administrator'." -ForegroundColor Red
    exit 1
}

# A click inside a console window puts it in "Select" mode, which pauses this script (and the download)
# until Esc is pressed. Switch that off for this window so a stray click over AnyDesk can't freeze it.
try {
    Add-Type -Namespace GlintLocalAI -Name Console -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int h);
[DllImport("kernel32.dll")] public static extern bool GetConsoleMode(IntPtr h, out uint m);
[DllImport("kernel32.dll")] public static extern bool SetConsoleMode(IntPtr h, uint m);
'@
    $hIn = [GlintLocalAI.Console]::GetStdHandle(-10)
    $mode = 0
    if ([GlintLocalAI.Console]::GetConsoleMode($hIn, [ref]$mode)) {
        # clear ENABLE_QUICK_EDIT_MODE (0x40), keep ENABLE_EXTENDED_FLAGS (0x80) so the change sticks
        [void][GlintLocalAI.Console]::SetConsoleMode($hIn, (($mode -band (-bnot 0x40)) -bor 0x80))
    }
} catch { }

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Dirs = [ordered]@{
    Root      = $InstallDir
    Ollama    = Join-Path $InstallDir "ollama"
    Models    = Join-Path $InstallDir "models"
    Logs      = Join-Path $InstallDir "logs"
    Scripts   = Join-Path $InstallDir "scripts"
    Downloads = Join-Path $InstallDir "downloads"
}
foreach ($d in $Dirs.Values) { New-Item -ItemType Directory -Force -Path $d | Out-Null }

$TranscriptPath = Join-Path $Dirs.Logs ("install-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")
Start-Transcript -Path $TranscriptPath | Out-Null

$TaskName = "GlintLocalAI-Ollama"
$TaskPath = "\GlintLocalAI\"
$ModelFile = Join-Path $InstallDir "model.txt"
$exitCode = 0
try {
    Get-ChildItem -Path $Here -File | Unblock-File -ErrorAction SilentlyContinue

    # 1. Check the computer --------------------------------------------------
    Step "Checking this computer"
    $ramGB = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
    $cpuName = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
    $gpuMB = 0
    $smi = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    $smiPath = if ($smi) { $smi.Source } elseif (Test-Path "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe") { "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe" } else { $null }
    if ($smiPath) {
        try {
            foreach ($line in @(& $smiPath --query-gpu=memory.total --format=csv,noheader,nounits 2>$null)) {
                $mb = 0; if ([int]::TryParse("$line".Trim(), [ref]$mb) -and $mb -gt $gpuMB) { $gpuMB = $mb }
            }
        } catch { $gpuMB = 0 }
    }
    Info "Processor:     $cpuName"
    Info "RAM:           $ramGB GB"
    if ($gpuMB -gt 0) { Info "NVIDIA card:   $([math]::Round($gpuMB / 1024)) GB" } else { Info "NVIDIA card:   none (the AI will run on the processor)" }

    if (-not $Model -and (Test-Path $ModelFile)) { $Model = (Get-Content $ModelFile -Raw).Trim() }
    if (-not $Model) {
        # gemma4:26b is a mixture-of-experts model (about 4B working at a time): best quality that still runs
        # on a processor. It needs about 20 GB of RAM while reading, so only on servers with 32 GB or more.
        if ($gpuMB -ge 20000 -or $ramGB -ge 30) { $Model = "gemma4:26b" } else { $Model = "gemma4:e4b" }
    }
    Good "AI model:      $Model"
    if ($Model -eq "gemma4:e4b") { Warn "This server has less than 32 GB of RAM, so the smaller model is used. It reads less accurately." }

    $drive = (Get-Item $InstallDir).PSDrive
    $freeGB = [math]::Round($drive.Free / 1GB)
    if ($freeGB -lt 30 -and -not (Test-Path (Join-Path $Dirs.Models "manifests"))) {
        throw "Only $freeGB GB free on drive $($drive.Name):. At least 30 GB is needed."
    }
    Info "Free disk:     $freeGB GB on $($drive.Name):"

    # 2. Stop anything already running (when re-installing) -------------------
    Step "Stopping any previous version"
    if (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
    }
    Get-Process | Where-Object { try { $_.Path -and $_.Path.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) } catch { $false } } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Good "Done"

    # 3. Ollama -----------------------------------------------------------------
    Step "Installing Ollama"
    $ollamaFound = Get-ChildItem $Dirs.Ollama -Recurse -Filter "ollama.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $ollamaFound -or $UpdateOllama) {
        $zip = Join-Path $Dirs.Downloads "ollama-windows-amd64.zip"
        Get-Download "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip" $zip
        Info "Unpacking Ollama (this takes a minute)"
        Expand-Archive -Path $zip -DestinationPath $Dirs.Ollama -Force
        $ollamaFound = Get-ChildItem $Dirs.Ollama -Recurse -Filter "ollama.exe" | Select-Object -First 1
        if (-not $ollamaFound) { throw "ollama.exe wasn't found in the downloaded archive." }
        Remove-Item $zip -Force -ErrorAction SilentlyContinue
    }
    $ollamaExe = $ollamaFound.FullName
    Copy-Item (Join-Path $Here "manage.ps1") $InstallDir -Force
    Good "Ollama ready: $ollamaExe"

    # 4. Start at boot ------------------------------------------------------------
    Step "Setting Ollama to start automatically at boot"
    $script = Join-Path $Dirs.Scripts "start-ollama.cmd"
    $log = Join-Path $Dirs.Logs "ollama.log"
    # 127.0.0.1 only: nothing on the network can reach it. The model is loaded when InvoiceDesk needs it and
    # unloaded 10 minutes after the last bill, so its memory goes back to Tally the rest of the time.
    Write-Ascii $script @"
@echo off
rem Starts Ollama for Glint InvoiceDesk. Run by the $TaskName scheduled task.
setlocal
set "OLLAMA_HOST=127.0.0.1:11434"
set "OLLAMA_MODELS=$($Dirs.Models)"
set "OLLAMA_KEEP_ALIVE=10m"
set "OLLAMA_NUM_PARALLEL=1"
set "OLLAMA_MAX_LOADED_MODELS=1"
set "OLLAMA_CONTEXT_LENGTH=8192"
set "LOG=$log"
:loop
if exist "%LOG%" for %%F in ("%LOG%") do if %%~zF GTR 20971520 move /y "%LOG%" "%LOG%.old" >nul
echo [%date% %time%] Starting Ollama>>"%LOG%"
"$ollamaExe" serve >>"%LOG%" 2>&1
echo [%date% %time%] Ollama stopped with exit code %errorlevel%. Restarting in 10 seconds.>>"%LOG%"
ping -n 11 127.0.0.1 >nul
goto loop
"@
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument "/c `"$script`"" -WorkingDirectory $InstallDir
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    # priority 7 = below normal, so Tally and InvoiceDesk stay quick while a bill is being read
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 `
        -RestartInterval (New-TimeSpan -Minutes 1) -Priority 7
    Register-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Action $action -Trigger $trigger -Principal $principal `
        -Settings $settings -Description "Runs the local AI (Ollama) for Glint InvoiceDesk on 127.0.0.1:11434." -Force | Out-Null
    Good "Scheduled task created: Task Scheduler > GlintLocalAI > $TaskName"

    Step "Starting Ollama"
    Start-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath
    if (-not (Wait-Local "http://127.0.0.1:11434/api/version" 120)) { throw "Ollama didn't start. Check $log" }
    Good "Ollama is running on this server only (127.0.0.1:11434)"

    # 5. Model ------------------------------------------------------------------
    Step "Downloading the AI model $Model (about 18 GB for gemma4:26b; this can take a while)"
    Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue | Disable-NetFirewallRule
    $env:OLLAMA_HOST = "127.0.0.1:11434"
    $pulled = $false
    for ($i = 1; $i -le 3 -and -not $pulled; $i++) {
        & $ollamaExe pull $Model
        if ($LASTEXITCODE -eq 0) { $pulled = $true } else { Warn "Download interrupted, resuming (attempt $($i + 1) of 3)..."; Start-Sleep -Seconds 10 }
    }
    if (-not $pulled) { throw "The model download failed. Check the internet connection and run Install.cmd again (it resumes)." }
    Set-Content -Path $ModelFile -Value $Model -Encoding ASCII
    Good "Model downloaded"

    # 6. Keep it off the internet ---------------------------------------------------
    Step "Blocking the AI programs from the internet"
    Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if ($NoInternetBlock) {
        Warn "Skipped (-NoInternetBlock)."
    } else {
        # every program file Ollama ships (it starts helper programs to run the model)
        $n = 0
        foreach ($prog in (Get-ChildItem $Dirs.Ollama -Recurse -Filter "*.exe" | ForEach-Object { $_.FullName })) {
            $n++
            New-NetFirewallRule -Name "GlintLocalAI-BlockOut-$n" -DisplayName "Glint Local AI - block internet ($(Split-Path $prog -Leaf) $n)" `
                -Group "GlintLocalAI" -Direction Outbound -Program $prog -Action Block -Profile Any | Out-Null
        }
        Good "$n firewall rules added (group 'GlintLocalAI'). InvoiceDesk on this server still reaches it."
    }

    # 7. Self-test ------------------------------------------------------------------
    $selfTestOk = $null
    if (-not $SkipSelfTest) {
        Step "Self-test: loading the model and asking it a question"
        Info "The first load takes a few minutes on a server without a graphics card."
        # Ollama writes its loading spinner to the error stream; under Windows PowerShell 5.1 with
        # ErrorActionPreference Stop, redirecting that would end the install, so relax it just here.
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $answer = (& $ollamaExe run $Model "Reply with only the word READY." 2>$null) -join " "
        $code = $LASTEXITCODE
        $ErrorActionPreference = $prev
        $selfTestOk = ($code -eq 0 -and $answer -match "READY")
        if ($selfTestOk) { Good "Self-test passed: the model answered." } else { Warn "Self-test didn't pass. The model said: $answer. See $log" }
    }

    Step "Finished"
    Good "The local AI is installed and starts automatically whenever the server boots."
    Info ""
    Info "In InvoiceDesk: Settings > Local AI on this server should now say 'Ready'."
    Info "It is used by itself when the built-in reader has problems with a bill, and on an invoice page"
    Info "you can click 'Read again with local AI'."
    Info ""
    Info "Check it any time (PowerShell as administrator):"
    Info "  & '$(Join-Path $InstallDir 'manage.ps1')' -Action Status"
    if ($selfTestOk -eq $false) { $exitCode = 2 }
} catch {
    Write-Host ""
    Write-Host "INSTALL FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Full log: $TranscriptPath" -ForegroundColor Red
    $exitCode = 1
} finally {
    Stop-Transcript | Out-Null
}
exit $exitCode
