@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pyw >nul 2>nul && (start "" pyw -3 "%~dp0main.pyw" %* & exit /b 0)
where pythonw >nul 2>nul && (start "" pythonw "%~dp0main.pyw" %* & exit /b 0)
echo Python не найден. Установите Python 3.11+ с python.org и запустите install.bat.
pause
exit /b 1
