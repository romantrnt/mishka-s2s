$ErrorActionPreference = 'Continue'
Stop-ScheduledTask -TaskName 'MISHKA-Expo-Boot' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName 'MISHKA-Expo-Boot' -Confirm:$false -ErrorAction SilentlyContinue
wsl.exe -d Ubuntu-24.04 -u server -- bash -lc "pkill -f '/home/server/mishka-expo/.venv/bin/python' || true"
netsh interface portproxy delete v4tov4 listenaddress=10.77.77.118 listenport=18025 | Out-Null
Remove-NetFirewallRule -DisplayName 'MISHKA-Expo-LAN-18025' -ErrorAction SilentlyContinue
if (Get-ScheduledTask -TaskName 'MISHKA-Stand' -ErrorAction SilentlyContinue) {
    Enable-ScheduledTask -TaskName 'MISHKA-Stand' | Out-Null
}
Write-Output "Rolled back MISHKA-Expo-Boot and restored MISHKA-Stand."