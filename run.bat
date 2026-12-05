@echo off
rem Roda direto do codigo-fonte (para desenvolver), sem gerar o .exe
cd /d "%~dp0"
if not exist .venv ( py -3 -m venv .venv & call .venv\Scripts\activate.bat & pip install -q -r requirements.txt ) else call .venv\Scripts\activate.bat
start "" pythonw app.py
