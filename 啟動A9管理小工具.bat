@echo off
chcp 65001 >nul
cd /d "%~dp0"

python --version >nul 2>&1
if errorlevel 1 (
    echo [錯誤] 找不到 Python！請先安裝 Python 3.10 以上，或直接到 GitHub Releases 下載免安裝 .exe 版。
    pause
    exit /b 1
)

if not exist "A9\a9_proto.py" (
    echo 首次啟動：正在下載 zkiiito/A9 協定模組...
    git clone https://github.com/zkiiito/A9.git A9
    if errorlevel 1 (
        echo [錯誤] 找不到 git 或下載失敗，請先安裝 Git，或直接下載 Releases 的 .exe 版。
        pause
        exit /b 1
    )
)

python -c "import broadlink" >nul 2>&1
if errorlevel 1 (
    echo 首次啟動：正在安裝 broadlink 套件...
    python -m pip install -r requirements.txt
)

echo 正在啟動 Chaotic IoT Toolkit (http://127.0.0.1:8090)...
python a9_manager.py
pause
