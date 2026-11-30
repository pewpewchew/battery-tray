@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Remove the "downloaded from the internet" mark so Windows stops warning about these files
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem -LiteralPath '%~dp0' -Recurse | Unblock-File" >nul 2>&1

echo Устанавливаю зависимости Battery Tray...
where py >nul 2>nul && (py -3 -m pip install --disable-pip-version-check -q -r requirements.txt) || (python -m pip install --disable-pip-version-check -q -r requirements.txt)
if %errorlevel% neq 0 (
    echo Не удалось установить зависимости. Установите Python 3.11+ с python.org
    echo и отметьте "Add python.exe to PATH".
    pause
    exit /b 1
)

rem Starts the widget and registers it to start with Windows (can be turned off in the tray menu)
call "%~dp0start.bat" --enable-autostart
echo.
echo Готово: иконка появилась в трее и будет запускаться вместе с Windows.
echo Отключить автозапуск: ПКМ по иконке, "Запускать вместе с Windows".
pause
