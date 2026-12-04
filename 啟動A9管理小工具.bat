@echo off
cd /d "%~dp0"
if not exist "A9\a9_proto.py" (
    echo 首次啟動：正在下載 zkiiito/A9 協定模組...
    git clone https://github.com/zkiiito/A9.git A9
)
echo 正在啟動 A9 與 Broadlink 本地管理小工具...
python a9_manager.py
pause
