$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$SERVER = "192.168.8.94"
$USER_NAME = "root"
$REMOTE_DIR = "/zoesoft/zoe-cdss-knowledge"

# SSH key authentication (no plaintext password; .deploy-tools is gitignored)
$KEY_FILE = Join-Path $PSScriptRoot ".deploy-tools\deploy_key"
if (-not (Test-Path $KEY_FILE)) {
    throw "SSH key not found: $KEY_FILE. Generate one with ssh-keygen and install the public key into the server's authorized_keys."
}
$SSH_ARGS = @(
    "-i", $KEY_FILE,
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=15"
)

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
    Write-Step "Packing local project into $ARCHIVE_NAME"
    if (Test-Path $LOCAL_ARCHIVE) {
        Remove-Item -Force $LOCAL_ARCHIVE
    }

    # Stage a clean copy before tar: a directory with a locked ACL (e.g.
    # .pytest_cache) makes the tar pass abort with "Cannot stat: Permission
    # denied" even when it is excluded, because bsdtar still stats it during
    # traversal. robocopy skips such entries by name, so the archive is built
    # from a tree that never contains the problematic path.
    $STAGING = Join-Path $env:TEMP "zoe_deploy_stage"
    if (Test-Path $STAGING) {
        Remove-Item -Recurse -Force $STAGING
    }
    New-Item -ItemType Directory -Force -Path $STAGING | Out-Null
    $robocopyArgs = @(
        $PSScriptRoot, $STAGING, "/E",
        "/XD", ".git", ".idea", ".claude", ".pytest_cache", "__pycache__",
              ".deploy-tools", "node_modules", "frontend/dist", ".venv", "backend/.venv",
              "tmp_tests",
        "/XF", "*.pyc", "*.stackdump", "output.log", ".env", "deploy.bat", "deploy.ps1",
              "deploy_run*.log", "verify5184*.log", "server*.log", "_fitz_debug.txt",
        "/NFL", "/NDL", "/NJH", "/NP", "/R:0", "/W:0"
    )
    & robocopy @robocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy staging failed with exit code $LASTEXITCODE"
    }

    $tarArgs = @(
        "-czf",
        $LOCAL_ARCHIVE,
        "-C",
        $STAGING,
        "."
    )
    Run-Checked "tar archive creation" { & tar @tarArgs }
    if (Test-Path $STAGING) {
        Remove-Item -Recurse -Force $STAGING
    }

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

# The local archive may contain backend/data (the dev SQLite DB and uploads).
# Back up the server's runtime data before extraction so a deploy cannot
# silently replace production documents/knowledge. Keep the latest 3 copies.
if [ -d "$REMOTE_DIR/backend/data" ]; then
    DATA_BACKUP="$REMOTE_DIR/backend/data_backup_$(date +%Y%m%d_%H%M%S).tar.gz"
    echo "==> Backing up backend/data to $DATA_BACKUP"
    tar -czf "$DATA_BACKUP" -C "$REMOTE_DIR/backend" data
    ls -1t "$REMOTE_DIR"/backend/data_backup_*.tar.gz 2>/dev/null | tail -n +4 | xargs -r rm -f
fi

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

echo "==> Cleaning up stale builds from previous interrupted deploys..."
# NOTE: the [b] trick prevents pkill from matching this script's own command line.
# Killing the old docker-compose build client cancels its BuildKit session,
# so stale downloads stop hogging bandwidth/CPU.
pkill -9 -f 'docker-compose [b]uild' 2>/dev/null || true
sleep 1

echo "==> Building Docker image (with real-time progress)..."
$DOCKER_COMPOSE_CMD build --progress=plain
echo "==> Starting container (Port 5185)..."
$DOCKER_COMPOSE_CMD up -d

echo "==> Checking container status:"
$DOCKER_COMPOSE_CMD ps

echo "==> Cleaning up unused Docker artifacts to free disk space..."
# Remove dangling images only (old <none> images left after a rebuild); keep tagged images
docker image prune -f || true
# Remove BuildKit build cache older than 7 days (requirements changes leave old pip layers)
docker builder prune -f --filter until=168h || true
# Do NOT use `docker system prune -a` or `--volumes`: this host also runs ES/Neo4j
# and other services; -a may remove images they still need, --volumes may delete data.

echo "==> Waiting for service health (http://localhost:5185/health, up to 120s)..."
HEALTHY=""
for i in $(seq 1 60); do
    if curl -fsS -m 5 http://localhost:5185/health >/dev/null 2>&1; then
        HEALTHY="yes"
        echo "Health check passed (after ~$((i * 2))s)."
        break
    fi
    sleep 2
done

if [ -z "$HEALTHY" ]; then
    echo "WARNING: health check did not pass within 120s. Inspecting container..."
    docker ps -a --filter name=zoe-cdss-knowledge --format '{{.Names}} | {{.Status}} | {{.Ports}}'
    echo "--- last 80 lines of container logs ---"
    docker logs --tail 80 zoe-cdss-knowledge 2>&1 || true
else
    echo "Service response:"
    curl -s http://localhost:5185/health
    echo ""
    echo "Published ports:"
    docker port zoe-cdss-knowledge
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
    Run-Checked "scp archive" { & scp @SSH_ARGS $LOCAL_ARCHIVE "${USER_NAME}@${SERVER}:/tmp/$ARCHIVE_NAME" }
    Run-Checked "scp remote script" { & scp @SSH_ARGS $LOCAL_REMOTE_SCRIPT "${USER_NAME}@${SERVER}:/tmp/$REMOTE_SCRIPT_NAME" }

    Write-Step "Executing remote deployment script..."
    Run-Checked "remote deploy" { & ssh @SSH_ARGS $USER_NAME@$SERVER "sed -i 's/\r$//' /tmp/$REMOTE_SCRIPT_NAME && bash /tmp/$REMOTE_SCRIPT_NAME" }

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
