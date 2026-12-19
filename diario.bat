@echo off
rem Roda a meia-noite: coleta (RSS + sitemaps), relatorio de ontem e curadoria com a LLM local.
cd /d "%~dp0"
set PYTHONUTF8=1
echo ===== %date% %time% >> diario.log
".venv\Scripts\python.exe" rodar.py >> diario.log 2>&1
".venv\Scripts\python.exe" curadoria.py >> diario.log 2>&1
