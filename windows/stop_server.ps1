# Stops the InvoiceDesk server that runs from this install folder (used by the installer before upgrading or removing).
$venv = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path + "\venv\"
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
  Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venv, [StringComparison]::OrdinalIgnoreCase) } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
