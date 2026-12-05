@echo off
rem Gera o Replicant portatil: dist\Replicant\Replicant.exe  +  dist\Replicant-portatil-win64.zip
cd /d "%~dp0"
where py >nul 2>nul || (echo Instale o Python 3.11+ em python.org marcando "Add python.exe to PATH". & pause & exit /b 1)

if not exist .venv py -3 -m venv .venv
call .venv\Scripts\activate.bat || (pause & exit /b 1)
python -m pip install -q -U pip || (pause & exit /b 1)
pip install -q -r requirements.txt pyinstaller || (pause & exit /b 1)
pip install -q cryptg 2>nul & rem opcional: deixa os downloads mais rapidos

python -c "import branding; branding.save_ico('replicant.ico')" || (pause & exit /b 1)
pyinstaller --noconfirm --clean --windowed --name Replicant --icon replicant.ico ^
  --hidden-import pystray._win32 --collect-submodules telethon app.py || (pause & exit /b 1)

powershell -NoProfile -Command "Compress-Archive -Path 'dist\Replicant' -DestinationPath 'dist\Replicant-portatil-win64.zip' -Force"
echo.
echo Pronto: dist\Replicant-portatil-win64.zip  (suba esse arquivo no GitHub Releases)
if /i not "%CI%"=="true" pause
