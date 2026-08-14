$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$SERVER = "192.168.8.94"
$USER_NAME = "root"
$PASSWORD = "zysoft@2025"
$REMOTE_DIR = "/zoesoft/zoe-cdss-knowledge"

$TOOLS_DIR = Join-Path $PSScriptRoot ".deploy-tools"
$PLINK = Join-Path $TOOLS_DIR "plink.exe"
$PSCP = Join-Path $TOOLS_DIR "pscp.exe"
$TIMESTAMP = Get-Date -Format "yyyyMMdd_HHmmss"
$ARCHIVE_NAME = "zoe_cdss_knowledge_$TIMESTAMP.tar.gz"
$REMOTE_SCRIPT_NAME = "deploy_zoe_$TIMESTAMP.sh"
$LOCAL_ARCHIVE = Join-Path $env:TEMP $ARCHIVE_NAME
$LOCAL_REMOTE_SCRIPT = Join-Path $env:TEMP $REMOTE_SCRIPT_NAME

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Ensure-Tool {
    param(
        [string]$Path,
        [string]$Url
    )

    if (Test-Path $Path) {
        return
    }

    New-Item -ItemType Directory -Force -Path $TOOLS_DIR | Out-Null
    Write-Step "Downloading $(Split-Path $Path -Leaf)"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $Url -OutFile $Path -UseBasicParsing
}

function Run-Checked {
    param(
        [string]$Name,
        [scriptblock]$Command
    )

    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Name failed with exit code $LASTEXITCODE"
    }
}

try {
    Write-Step "Preparing PuTTY command line tools (plink & pscp)"
    Ensure-Tool -Path $PLINK -Url "https://the.earth.li/~sgtatham/putty/latest/w64/plink.exe"
    Ensure-Tool -Path $PSCP -Url "https://the.earth.li/~sgtatham/putty/latest/w64/pscp.exe"

    Write-Step "Trusting SSH host key for $SERVER"
    cmd.exe /c "echo y| `"$PLINK`" -batch -ssh -l $USER_NAME -pw `"$PASSWORD`" $SERVER exit" | Out-Host

    Write-Step "Packing local project into $ARCHIVE_NAME"
    if (Test-Path $LOCAL_ARCHIVE) {
        Remove-Item -Force $LOCAL_ARCHIVE
    }

    $tarArgs = @(
        "--exclude=.git",
        "--exclude=.idea",
        "--exclude=.claude",
        "--exclude=.pytest_cache",
        "--exclude=__pycache__",
        "--exclude=.deploy-tools",
        "--exclude=node_modules",
        "--exclude=frontend/node_modules",
        "--exclude=frontend/dist",
        "--exclude=.venv",
        "--exclude=backend/.venv",
        "--exclude=*.pyc",
        "--exclude=*.stackdump",
        "--exclude=output.log",
        "--exclude=deploy.bat",
        "--exclude=deploy.ps1",
        "-czf",
        $LOCAL_ARCHIVE,
        "-C",
        $PSScriptRoot,
        "."
    )
    Run-Checked "tar archive creation" { & tar @tarArgs }

    Write-Step "Verifying archive size: $([math]::Round(((Get-Item $LOCAL_ARCHIVE).Length / 1MB), 2)) MB"

    $remoteScript = @'
#!/bin/bash
set -e

export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
[ -f /etc/profile ] && source /etc/profile 2>/dev/null || true
[ -f ~/.bashrc ] && source ~/.bashrc 2>/dev/null || true

REMOTE_DIR="__REMOTE_DIR__"
ARCHIVE="/tmp/__ARCHIVE_NAME__"
REMOTE_SCRIPT="/tmp/__REMOTE_SCRIPT_NAME__"

# Check and fix outdated/broken Docker registry mirrors (e.g. hub-mirror.c.163.com)
if [ -f /etc/docker/daemon.json ]; then
    if grep -q -E "hub-mirror\.c\.163\.com|ustc\.edu\.cn" /etc/docker/daemon.json; then
        echo "==> Removing obsolete Docker registry mirrors (hub-mirror.c.163.com) from /etc/docker/daemon.json..."
        cat << 'EOF' > /etc/docker/daemon.json
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://docker.1ms.run",
    "https://dockerproxy.net"
  ]
}
EOF
        echo "==> Restarting Docker daemon to apply new mirrors..."
        systemctl restart docker || true
        sleep 3
    fi
elif [ ! -d /etc/docker ]; then
    mkdir -p /etc/docker
fi

echo "==> Target Deployment Directory: $REMOTE_DIR"
mkdir -p "$REMOTE_DIR"

# Preserve existing backend/.env on server if present
if [ -f "$REMOTE_DIR/backend/.env" ]; then
    echo "==> Backing up existing backend/.env"
    cp "$REMOTE_DIR/backend/.env" /tmp/zoe_backend_env_backup
fi

echo "==> Cleaning old source directories on server to purge deleted files..."
rm -rf "$REMOTE_DIR/frontend/src" "$REMOTE_DIR/backend/app"

echo "==> Extracting project files..."
tar -xzf "$ARCHIVE" -C "$REMOTE_DIR"
rm -f "$ARCHIVE"
rm -f "$REMOTE_SCRIPT"

# Restore backend/.env if backup existed, else initialize from .env.example
if [ -f /tmp/zoe_backend_env_backup ]; then
    echo "==> Restoring backend/.env"
    cp /tmp/zoe_backend_env_backup "$REMOTE_DIR/backend/.env"
    rm -f /tmp/zoe_backend_env_backup
elif [ ! -f "$REMOTE_DIR/backend/.env" ] && [ -f "$REMOTE_DIR/backend/.env.example" ]; then
    echo "==> Creating initial backend/.env from .env.example"
    cp "$REMOTE_DIR/backend/.env.example" "$REMOTE_DIR/backend/.env"
fi

# Ensure data directory exists with write permissions
mkdir -p "$REMOTE_DIR/backend/data"
chmod -R 777 "$REMOTE_DIR/backend/data"

cd "$REMOTE_DIR"

# Detect Docker Compose command
if command -v docker-compose &>/dev/null; then
    DOCKER_COMPOSE_CMD="docker-compose"
elif docker compose version &>/dev/null; then
    DOCKER_COMPOSE_CMD="docker compose"
else
    echo "ERROR: Neither docker-compose nor docker compose plugin found on server!"
    exit 1
fi

echo "==> Using compose command: $DOCKER_COMPOSE_CMD"

echo "==> Removing any existing app containers to prevent name conflicts..."
# A prior failed/interrupted deploy can leave a renamed leftover (e.g. <id>_zoe-cdss-knowledge)
# that blocks the next recreate with "container name already in use". Clean it up first.
# Matches both the new name and legacy zoe-cdss-app (from before the rename).
$DOCKER_COMPOSE_CMD down --remove-orphans 2>/dev/null || true
docker ps -a --format '{{.Names}}' | grep -E 'zoe-cdss-(app|knowledge)' | xargs -r docker rm -f 2>/dev/null || true

echo "==> Building Docker image and starting container (Port 5185)..."
$DOCKER_COMPOSE_CMD up --build -d

echo "==> Checking container status:"
$DOCKER_COMPOSE_CMD ps

echo "==> Cleaning up dangling Docker images to free disk space..."
docker image prune -f || true

echo "==> Service Health Check (http://localhost:5185/health):"
sleep 3
if command -v curl &>/dev/null; then
    curl -s http://localhost:5185/health || echo "Health check ping complete"
fi

echo ""
echo "=========================================================="
echo " Deployment Complete!"
echo " Access URL: http://192.168.8.94:5185"
echo "=========================================================="
'@

    $remoteScript = $remoteScript.Replace("__REMOTE_DIR__", $REMOTE_DIR)
    $remoteScript = $remoteScript.Replace("__ARCHIVE_NAME__", $ARCHIVE_NAME)
    $remoteScript = $remoteScript.Replace("__REMOTE_SCRIPT_NAME__", $REMOTE_SCRIPT_NAME)
    $remoteScript = $remoteScript.Replace("`r`n", "`n").Replace("`r", "`n")
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($LOCAL_REMOTE_SCRIPT, $remoteScript, $utf8NoBom)

    Write-Step "Uploading archive and deployment script to server ($SERVER)..."
    Run-Checked "pscp archive" { & $PSCP -batch -scp -pw $PASSWORD $LOCAL_ARCHIVE "${USER_NAME}@${SERVER}:/tmp/$ARCHIVE_NAME" }
    Run-Checked "pscp remote script" { & $PSCP -batch -scp -pw $PASSWORD $LOCAL_REMOTE_SCRIPT "${USER_NAME}@${SERVER}:/tmp/$REMOTE_SCRIPT_NAME" }

    Write-Step "Executing remote deployment script..."
    Run-Checked "remote deploy" { & $PLINK -batch -ssh -l $USER_NAME -pw $PASSWORD $SERVER "sed -i 's/\r$//' /tmp/$REMOTE_SCRIPT_NAME && bash /tmp/$REMOTE_SCRIPT_NAME" }

    Write-Step "Deployment Succeeded!"
}
finally {
    if (Test-Path $LOCAL_ARCHIVE) {
        Remove-Item -Force $LOCAL_ARCHIVE
    }
    if (Test-Path $LOCAL_REMOTE_SCRIPT) {
        Remove-Item -Force $LOCAL_REMOTE_SCRIPT
    }
}
