@echo off
rem Downloader4All - window version. Double-click to open.
rem Files are saved under downloads\ next to this file unless you pick another folder.
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%core"
start "" "%ROOT%core\.venv\Scripts\pythonw.exe" -m downloader4all.gui -o "%ROOT%downloads"
