@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "ADB=C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe"
if not exist "%ADB%" set "ADB=adb"

"%ADB%" connect 127.0.0.1:16416 >nul 2>&1
echo --- Online devices ---
"%ADB%" devices
echo.
set /p "SERIAL=Serial (mac dinh 127.0.0.1:16416, bam Enter): "
if "%SERIAL%"=="" set "SERIAL=127.0.0.1:16416"

echo.
echo [1/2] Cai dat Google One ...
"%ADB%" -s "%SERIAL%" install-multiple -r "google_one\base.apk" "google_one\split_config.en.apk" "google_one\split_config.hdpi.apk" "google_one\split_config.x86_64.apk"

echo.
echo [2/2] Cai dat Google Play Store ...
"%ADB%" -s "%SERIAL%" install-multiple -r -d "play_store\base.apk" "play_store\split_config.en.apk" "play_store\split_config.x86_64.apk" "play_store\split_phonesky_data_loader.apk" "play_store\split_phonesky_data_loader.config.x86_64.apk"

echo.
echo Hoan tat!
pause
