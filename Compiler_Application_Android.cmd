@echo off
setlocal
cd /d "%~dp0"
set "STORY_EDITION=Distribution"
set "STORY_APK=LesPortesImaginaire.apk"
if /I "%~1"=="personal" (
  set "STORY_EDITION=Personal"
  set "STORY_APK=LesPortesImaginaire-Personnel.apk"
) else if not "%~1"=="" (
  echo Usage : %~nx0 [personal]
  exit /b 2
)
if exist "%ProgramFiles%\Android\Android Studio\jbr\bin\java.exe" set "JAVA_HOME=%ProgramFiles%\Android\Android Studio\jbr"
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
pushd "%~dp0android"
call gradlew.bat --no-daemon test%STORY_EDITION%DebugUnitTest lint%STORY_EDITION%Debug assemble%STORY_EDITION%Debug
set "STORY_BUILD_RESULT=%ERRORLEVEL%"
popd
if not "%STORY_BUILD_RESULT%"=="0" (
  echo La compilation Android a echoue.
  pause
  exit /b %STORY_BUILD_RESULT%
)
if not exist "%~dp0dist\android" mkdir "%~dp0dist\android"
copy /Y "%~dp0android\app\build\outputs\apk\%STORY_EDITION%\debug\app-%STORY_EDITION%-debug.apk" "%~dp0dist\android\%STORY_APK%.partial"
if errorlevel 1 (
  pause
  exit /b 1
)
move /Y "%~dp0dist\android\%STORY_APK%.partial" "%~dp0dist\android\%STORY_APK%"
if errorlevel 1 (
  pause
  exit /b 1
)
echo APK prete : %~dp0dist\android\%STORY_APK%
pause
