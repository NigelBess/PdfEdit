@echo off
rem Starts the PDF text editor and opens it in your browser.
cd /d "%~dp0"
python -c "import pymupdf" 2>nul || python -m pip install -r requirements.txt
python -m pdfedit %*
