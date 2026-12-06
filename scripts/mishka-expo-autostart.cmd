@echo off
setlocal enabledelayedexpansion
set LOGFILE=C:\Users\Users\mishka-expo-rollback\autostart.log
echo [%date% %time%] Starting MISHKA-Expo-Boot >> "%LOGFILE%"
for /f "usebackq delims=" %%i in (`wsl.exe -d Ubuntu-24.04 -u server -- bash -lc "hostname -I | awk '{print $1}'"`) do set WSL_IP=%%i
echo [%date% %time%] WSL_IP=!WSL_IP! >> "%LOGFILE%"
if not "!WSL_IP!"=="" (
    netsh interface portproxy delete v4tov4 listenaddress=10.77.77.118 listenport=18025 >nul 2>&1
    netsh interface portproxy add v4tov4 listenaddress=10.77.77.118 listenport=18025 connectaddress=!WSL_IP! connectport=18025 >> "%LOGFILE%" 2>&1
)
wsl.exe -d Ubuntu-24.04 -u server -- bash -lc "pkill -f '/home/server/mishka-expo/.venv/bin/python' || true" >> "%LOGFILE%" 2>&1
wsl.exe -d Ubuntu-24.04 -u server -- bash -lc "cd /home/server/mishka-expo && mkdir -p logs && exec ./start.sh >> /home/server/mishka-expo/logs/autostart.log 2>&1"