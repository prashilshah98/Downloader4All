@echo off
rem Downloader4All - gofile, Filester and Bunkr links in one command.
rem Usage: d4a.cmd <links and/or links.txt> [options]      (d4a.cmd --help for all options)
rem Files are saved under downloads\<site>\<album or folder>\ next to this file.
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%core"
"%ROOT%core\.venv\Scripts\python.exe" -m downloader4all -o "%ROOT%downloads" %*
exit /b %ERRORLEVEL%
