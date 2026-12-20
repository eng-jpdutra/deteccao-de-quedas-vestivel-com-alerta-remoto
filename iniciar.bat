@echo off
rem Abre o iniciar.ps1 com dois cliques: liga a ponte (ou o gateway) e confere o
rem servidor da VPS. O "pause" segura a janela para ler um erro antes de fechar.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0iniciar.ps1" %*
pause
