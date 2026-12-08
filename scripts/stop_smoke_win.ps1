$c = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if ($c) { Stop-Process -Id $c.OwningProcess -Force; Write-Host "SERVER_STOPPED" } else { Write-Host "SERVER_NOT_LISTENING" }
Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" | Where-Object { $_.CommandLine -like "*localhost.run*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ("TUNNEL_STOPPED pid=" + $_.ProcessId) }
Write-Host "CLEANUP_DONE"
