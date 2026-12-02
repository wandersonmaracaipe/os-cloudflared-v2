@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
REM ============================================================
REM Compila nova versao do cloudflared (FreeBSD amd64) e
REM regenera o catalogo PKG do os-cloudflared-v2.
REM Uso: atualizar_cloudflared.bat [versao]   (ex.: 2026.11.2)
REM Sem argumento, usa a ultima release do GitHub da Cloudflare.
REM Requisitos: git, go, python (3.14+ ou zstd no PATH), curl
REM ============================================================

set "SCRIPTS=%~dp0"
for %%I in ("%SCRIPTS%..") do set "ROOT=%%~fI"
set "WORK=%TEMP%\cloudflared_build"
set "VERSION=%~1"

if "%VERSION%"=="" (
  echo [1/5] Consultando ultima release da Cloudflare...
  for /f "usebackq delims=" %%V in (`curl -fsSL https://api.github.com/repos/cloudflare/cloudflared/releases/latest ^| python -I -c "import sys,json;print(json.load(sys.stdin)['tag_name'])"`) do set "VERSION=%%V"
)
if "%VERSION%"=="" (echo ERRO: nao foi possivel obter a versao. & exit /b 1)
set "VERSION=%VERSION:v=%"
echo Versao alvo: %VERSION%

REM Versao ja publicada?
if exist "%ROOT%\packages\cloudflared-%VERSION%.pkg" (
  echo cloudflared %VERSION% ja esta no catalogo. Nada a fazer.
  exit /b 0
)

echo [2/5] Clonando cloudflared %VERSION%...
if exist "%WORK%" rmdir /s /q "%WORK%"
git clone --depth 1 --branch %VERSION% https://github.com/cloudflare/cloudflared.git "%WORK%\src" || (echo ERRO no clone & exit /b 1)

echo [3/5] Aplicando patches FreeBSD...
copy /y "%SCRIPTS%system_collector_freebsd.go.txt" "%WORK%\src\diagnostic\system_collector_freebsd.go" >nul
python -I "%SCRIPTS%patch_freebsd.py" "%WORK%\src" || (echo ERRO nos patches & exit /b 1)

echo [4/5] Compilando para FreeBSD amd64...
for /f %%T in ('python -I -c "import datetime;print(datetime.datetime.now(datetime.UTC).strftime('%%Y-%%m-%%dT%%H:%%M:%%SZ'))"') do set "BT=%%T"
pushd "%WORK%\src"
set CGO_ENABLED=0
set GOOS=freebsd
set GOARCH=amd64
set GOTOOLCHAIN=auto
go build -trimpath -ldflags="-s -w -X main.Version=%VERSION% -X main.BuildTime=%BT%" -o "%WORK%\cloudflared" ./cmd/cloudflared
set RC=%ERRORLEVEL%
popd
if not "%RC%"=="0" (echo ERRO na compilacao & exit /b 1)

echo [5/5] Gerando pacotes e catalogo...
python "%SCRIPTS%build_repo.py" --cloudflared-bin "%WORK%\cloudflared" --cloudflared-version %VERSION% || (echo ERRO no build_repo & exit /b 1)

echo.
echo OK. Atualize CHANGELOG.md se desejar e publique: git add packages README.md ^&^& git commit ^&^& git push
endlocal
