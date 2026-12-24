@echo off
REM Doppelklick: PhotoVault auch vom Handy im Heimnetz, mit Passwort.
REM Dasselbe wie "start.bat lan"; wieder aus: start.bat lan-aus
call "%~dp0start.bat" lan
exit /b %ERRORLEVEL%
