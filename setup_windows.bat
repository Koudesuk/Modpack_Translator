@echo off
setlocal

where uv >nul 2>nul
if errorlevel 1 (
    set "MSG_B64=5om+5LiN5YiwIHV244CC6KuL5YWI5a6J6KOdIHV277yaaHR0cHM6Ly9kb2NzLmFzdHJhbC5zaC91di8="
    call :msg
    goto fail
)

set "MSG_B64=5q2j5Zyo5ZCM5q2lIFB5dGhvbiDnkrDlooMuLi4="
call :msg
uv python install 3.12
if errorlevel 1 goto fail
uv sync --managed-python --python 3.12 --inexact --no-install-package llama-cpp-python
if errorlevel 1 goto fail

set "MSG_B64=5q2j5Zyo5YG15ris56Gs6auU5Lim5Yid5aeL5YyW5pys5qmf5qih5Z6L5b6M56uvLi4u"
call :msg
uv run python scripts\setup_backend.py %*
if errorlevel 1 goto fail

powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_windows_launcher.ps1 >nul 2>nul

set "MSG_B64=5Yid5aeL5YyW5a6M5oiQ44CC6KuL5L2/55So5Lul5LiL5oyH5Luk5ZWf5YuV56iL5byP77ya"
call :msg
echo uv run python main.py
echo Or double-click the versioned launcher EXE in this folder.
set "RC=0"
goto end

:fail
set "MSG_B64=5Yid5aeL5YyW5aSx5pWX77yM6KuL5p+l55yL5LiK5pa555qE6Yyv6Kqk6KiK5oGv44CC"
call :msg
set "RC=1"

:end
rem Double-clicked (cmd started with /c): the window closes on exit, so wait for a
rem key press to let the user read the result. No pause inside an open command
rem prompt. Auto-update runs this hidden with stdin = NUL, where pause returns at once.
rem Substitute into variables first: a "=" inside an IF operand breaks the comparison.
rem pause >nul: after :msg the console is UTF-8 and cmd would print its prompt in English.
setlocal EnableDelayedExpansion
set "CMDLINE=!cmdcmdline!"
set "WITHOUT_C=!CMDLINE:/c =!"
if /i not "!WITHOUT_C!"=="!CMDLINE!" (
    set "MSG_B64=5oyJ5Lu75oSP6Y216Zec6ZaJ6YCZ5YCL6KaW56qX44CC"
    call :msg
    pause >nul
)
exit /b %RC%

:msg
powershell -NoProfile -Command "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Host ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:MSG_B64)))"
exit /b 0
