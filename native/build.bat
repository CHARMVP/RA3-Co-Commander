@echo off
setlocal
set "ROOT=%~dp0"
set "OUT=%ROOT%build"
if not exist "%OUT%" mkdir "%OUT%"

set "VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars32.bat"
if not exist "%VCVARS%" (
    for /f "usebackq tokens=*" %%i in (`"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -property installationPath`) do (
        set "VCVARS=%%i\VC\Auxiliary\Build\vcvars32.bat"
    )
)
if not exist "%VCVARS%" (
    echo ERROR: vcvars32.bat not found. Install Visual Studio BuildTools with x86 C++ workload.
    exit /b 1
)

call "%VCVARS%" >nul
if errorlevel 1 exit /b 1

set "CFLAGS=/nologo /std:c++17 /EHsc /W4 /O2 /I"%ROOT%include""

echo [1/4] Building ra3_co_commander.dll (x86)...
cl %CFLAGS% /LD "%ROOT%src\dllmain.cpp" "%ROOT%src\pipe_server.cpp" "%ROOT%src\x86_hook.cpp" "%ROOT%src\ra3_engine.cpp" /Fo"%OUT%\\" /Fe"%OUT%\ra3_co_commander.dll"
if errorlevel 1 exit /b 1

echo [2/4] Building ra3_injector.exe (x86)...
cl %CFLAGS% "%ROOT%src\injector.cpp" /Fo"%OUT%\\" /Fe"%OUT%\ra3_injector.exe"
if errorlevel 1 exit /b 1

echo [3/4] Building ra3_bridge_sim.exe (x86)...
cl %CFLAGS% "%ROOT%src\bridge_sim.cpp" "%ROOT%src\pipe_server.cpp" /Fo"%OUT%\\" /Fe"%OUT%\ra3_bridge_sim.exe"
if errorlevel 1 exit /b 1

echo [4/4] Building native_tests.exe (x86)...
cl %CFLAGS% "%ROOT%tests\native_tests.cpp" "%ROOT%src\pipe_server.cpp" "%ROOT%src\x86_hook.cpp" /Fo"%OUT%\\" /Fe"%OUT%\native_tests.exe"
if errorlevel 1 exit /b 1

echo Build succeeded: %OUT%
endlocal
