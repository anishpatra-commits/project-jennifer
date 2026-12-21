@echo off
setlocal
cd /d "%~dp0"

echo Starting Jennifer + Chrome...

REM Fast port checks (<150ms each) before launching any missing background service
powershell -NoProfile -Command "function Test-Port($p){ $c=New-Object Net.Sockets.TcpClient; try{ $ar=$c.BeginConnect('127.0.0.1',$p,$null,$null); $ok=$ar.AsyncWaitHandle.WaitOne(150); if($ok){$c.EndConnect($ar); return $true} }catch{} finally{$c.Close()}; return $false }; if(-not (Test-Port 11434)){ $ol=\"$env:LOCALAPPDATA\Programs\Ollama\ollama.exe\"; if(Test-Path $ol){ Start-Process -FilePath $ol -ArgumentList 'serve' -WindowStyle Hidden } }; if(-not (Test-Port 3001)){ Start-Process -FilePath 'node.exe' -ArgumentList 'index.js' -WorkingDirectory '%~dp0whatsapp-bridge' -WindowStyle Minimized }; if(-not (Test-Port 8000)){ Start-Process -FilePath '%~dp0.venv\Scripts\python.exe' -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000' -WorkingDirectory '%~dp0backend' -WindowStyle Minimized }"

REM Launch visible Google Chrome on your desktop with remote debugging enabled for Jennifer
set "CHROME_EXE=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME_EXE%" set "CHROME_EXE=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if exist "%CHROME_EXE%" (
    start "" "%CHROME_EXE%" --remote-debugging-port=9222 --user-data-dir="%~dp0data\chrome_jennifer_profile" --no-first-run --no-default-browser-check "http://127.0.0.1:8000/"
) else (
    start "" "http://127.0.0.1:8000/"
)

endlocal
