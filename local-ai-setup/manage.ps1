<#
  Glint Local AI - day-to-day management.
  Run in PowerShell opened with "Run as administrator", from C:\GlintLocalAI:

    .\manage.ps1 -Action Status                       is it running? which model? in memory?
    .\manage.ps1 -Action Restart                      restart the AI
    .\manage.ps1 -Action Stop | Start
    .\manage.ps1 -Action Logs                         show the latest log lines
    .\manage.ps1 -Action ChangeModel -Model gemma4:e4b
    .\manage.ps1 -Action AllowInternet | BlockInternet
    .\manage.ps1 -Action Uninstall

  To read a bill with it, open the invoice in InvoiceDesk and click "Read again with local AI".
#>
[CmdletBinding()]
param(
    [ValidateSet("Status", "Start", "Stop", "Restart", "Logs", "ChangeModel", "AllowInternet", "BlockInternet", "Uninstall")]
    [string]$Action = "Status",
    [string]$Model,
    [string]$InstallDir = "C:\GlintLocalAI"
)

$ErrorActionPreference = "Stop"
$TaskName = "GlintLocalAI-Ollama"
$TaskPath = "\GlintLocalAI\"
$ModelFile = Join-Path $InstallDir "model.txt"

function Good([string]$Text) { Write-Host $Text -ForegroundColor Green }
function Bad([string]$Text) { Write-Host $Text -ForegroundColor Red }
function Warn([string]$Text) { Write-Host $Text -ForegroundColor Yellow }

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-Local([string]$Path) {
    $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:11434$Path")
    $req.Proxy = $null
    $req.Timeout = 10000
    try { $resp = $req.GetResponse() } catch { return $null }
    $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [Text.Encoding]::UTF8)
    $text = $sr.ReadToEnd()
    $sr.Close(); $resp.Close()
    return $text | ConvertFrom-Json
}

function Stop-All {
    Stop-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
    Get-Process | Where-Object { try { $_.Path -and $_.Path.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) } catch { $false } } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

function Start-All { Start-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath }

function Set-InternetBlock([bool]$Block) {
    $rules = Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue
    if (-not $rules) { Warn "No GlintLocalAI firewall rules found."; return }
    if ($Block) { $rules | Enable-NetFirewallRule } else { $rules | Disable-NetFirewallRule }
}

if ($Action -ne "Logs" -and -not (Test-Admin)) {
    Bad "Please open PowerShell with 'Run as administrator' for this action."
    exit 1
}

switch ($Action) {
    "Status" {
        $task = Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -ErrorAction SilentlyContinue
        if ($task) { Write-Host "Scheduled task:  $TaskName $($task.State)" } else { Bad "Scheduled task $TaskName is missing. Run Install.cmd again." }
        $rules = @(Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue)
        Write-Host "Internet block:  $(@($rules | Where-Object { $_.Enabled -eq 'True' }).Count) of $($rules.Count) firewall rules on"
        $v = Get-Local "/api/version"
        if (-not $v) { Bad "Ollama: not answering on 127.0.0.1:11434. Run: .\manage.ps1 -Action Restart"; break }
        Write-Host "Ollama:          version $($v.version)"
        $want = if (Test-Path $ModelFile) { (Get-Content $ModelFile -Raw).Trim() } else { "?" }
        $installed = @((Get-Local "/api/tags").models | ForEach-Object { $_.name })
        $loaded = @((Get-Local "/api/ps").models | ForEach-Object { "$($_.name) ($([math]::Round($_.size / 1GB)) GB)" })
        Write-Host "Model:           $want"
        Write-Host "Installed:       $($installed -join ', ')"
        Write-Host "In memory now:   $(if ($loaded) { $loaded -join ', ' } else { 'none (loads when InvoiceDesk sends a bill, unloads 10 minutes later)' })"
        if ($installed -contains $want -or $installed -contains "$want`:latest") { Good "READY" } else { Bad "NOT READY: model $want is not installed. Run Install.cmd again." }
    }
    "Start" { Start-All; Good "Started." }
    "Stop" { Stop-All; Good "Stopped. It starts again at the next reboot, or run -Action Start." }
    "Restart" { Stop-All; Start-All; Good "Restarted." }
    "Logs" {
        foreach ($name in @("ollama.log")) {
            $path = Join-Path $InstallDir "logs\$name"
            if (Test-Path $path) { Write-Host "----- $path" -ForegroundColor Cyan; Get-Content $path -Tail 40 }
        }
    }
    "ChangeModel" {
        if (-not $Model) { Bad "Give a model name, e.g. -Model gemma4:e4b"; exit 1 }
        $ollama = Get-ChildItem (Join-Path $InstallDir "ollama") -Recurse -Filter "ollama.exe" | Select-Object -First 1
        $wasBlocked = @(Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -eq "True" }).Count -gt 0
        if ($wasBlocked) { Set-InternetBlock $false }
        try {
            $env:OLLAMA_HOST = "127.0.0.1:11434"
            & $ollama.FullName pull $Model
            if ($LASTEXITCODE -ne 0) { throw "Download of $Model failed." }
        } finally {
            if ($wasBlocked) { Set-InternetBlock $true }
        }
        Set-Content -Path $ModelFile -Value $Model -Encoding ASCII
        Good "Downloaded $Model. In InvoiceDesk's config.ini set [local_ai] model = $Model, then Settings > Reload config.ini."
    }
    "AllowInternet" { Set-InternetBlock $false; Warn "Ollama can reach the internet. Run -Action BlockInternet when you're done." }
    "BlockInternet" { Set-InternetBlock $true; Good "Ollama is blocked from the internet again." }
    "Uninstall" {
        Stop-All
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Confirm:$false -ErrorAction SilentlyContinue
        Get-NetFirewallRule -DisplayGroup "GlintLocalAI" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        Good "Scheduled task and firewall rules removed."
        $answer = Read-Host "Type DELETE to also delete $InstallDir (Ollama, the downloaded model and logs)"
        if ($answer -ceq "DELETE") {
            Set-Location $env:SystemRoot
            Remove-Item $InstallDir -Recurse -Force
            Good "$InstallDir deleted."
        } else {
            Write-Host "Kept $InstallDir."
        }
    }
}
