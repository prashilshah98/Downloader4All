@echo off
rem Builds dist\Downloader4All.exe: one file, no Python needed on the PC that runs it.
rem Needs the project set up (python -m uv sync in core\); installs PyInstaller into core\.venv.
setlocal
set "ROOT=%~dp0"
set "PY=%ROOT%core\.venv\Scripts\python.exe"
pushd "%ROOT%core"
python -m uv sync --group build || goto :fail
popd
set "PYTHONPATH=%ROOT%core"
"%PY%" "%ROOT%packaging\make_icon.py" "%ROOT%packaging\downloader4all.ico" || goto :fail
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name Downloader4All ^
  --icon "%ROOT%packaging\downloader4all.ico" --paths "%ROOT%core" ^
  --collect-submodules downloader4all ^
  --distpath "%ROOT%dist" --workpath "%ROOT%build" --specpath "%ROOT%build" ^
  "%ROOT%packaging\d4a_gui.py" || goto :fail
echo.
echo Built: %ROOT%dist\Downloader4All.exe
exit /b 0
:fail
popd 2>nul
echo Build failed.
exit /b 1
