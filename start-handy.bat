@echo off
REM Doppelklick: PhotoVault auch vom Handy im Heimnetz, mit Passwort.
REM Dasselbe wie "start.bat lan"; wieder aus: start.bat lan-aus
if not exist "%~dp0start.bat" (
    echo   Bitte erst die ZIP entpacken: Rechtsklick, "Alle extrahieren".
    pause
    exit /b 1
)
call "%~dp0start.bat" lan
exit /b %ERRORLEVEL%
