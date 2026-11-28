@echo off
cd /d "E:\ClaudeCode\my-project"
set PYTHONPATH=E:\ClaudeCode\my-project\.pip-packages
"F:\tools\Python311\python.exe" app.py > "E:\ClaudeCode\my-project\server_output.log" 2>&1
