@echo off
rem Gera o Replicant portatil: dist\Replicant\Replicant.exe  +  dist\Replicant-portatil-win64.zip
cd /d "%~dp0"
where py >nul 2>nul || (echo Instale o Python 3.12 em python.org marcando "Add python.exe to PATH". & pause & exit /b 1)
py -3.12 --version >nul 2>nul
if errorlevel 1 (
  echo Precisa do Python 3.12 ^(o 3.14 ainda nao funciona com o PyInstaller/Telethon^).
  echo Instale com:  winget install -e --id Python.Python.3.12
  echo Depois feche esta janela e rode o build.bat de novo.
  pause & exit /b 1
)

if exist .venv\Scripts\python.exe (.venv\Scripts\python.exe --version | findstr /c:"3.12" >nul || rmdir /s /q .venv)
if not exist .venv py -3.12 -m venv .venv
call .venv\Scripts\activate.bat || (pause & exit /b 1)
python -m pip install -q -U pip || (pause & exit /b 1)
pip install -q -r requirements.txt pyinstaller || (pause & exit /b 1)
pip install -q cryptg 2>nul & rem opcional: deixa os downloads mais rapidos

python -c "import branding; branding.save_ico('replicant.ico')" || (pause & exit /b 1)
pyinstaller --noconfirm --clean --windowed --name Replicant --icon replicant.ico ^
  --hidden-import pystray._win32 --collect-submodules telethon app.py || (pause & exit /b 1)

if not exist dist\Replicant\Replicant.exe (echo O build falhou: veja as mensagens acima. & pause & exit /b 1)
rmdir /s /q build 2>nul
powershell -NoProfile -Command "Compress-Archive -Path 'dist\Replicant' -DestinationPath 'dist\Replicant-portatil-win64.zip' -Force"
echo.
echo Pronto! Abra: dist\Replicant\Replicant.exe
echo Para o GitHub Releases, suba: dist\Replicant-portatil-win64.zip
if /i not "%CI%"=="true" pause
