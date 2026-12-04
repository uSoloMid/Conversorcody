@echo off
cd /d "%~dp0"
python pdf_to_epub_auto.py %*
echo.
pause
