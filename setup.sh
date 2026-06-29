#!/usr/bin/env bash
# setup.sh - Install defoogi and prepare the build environment
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFOOGI_REPO="https://github.com/FozzTexx/defoogi"
DEFOOGI_DIR="$SCRIPT_DIR/defoogi-src"
INSTALL_DIR="/usr/local/bin"

echo "=== autoFnProjectBuilder setup ==="

# 1. Check prerequisites
echo "Checking prerequisites..."

if ! command -v brew &>/dev/null; then
    echo "ERROR: Homebrew not found. Install it first: https://brew.sh"
    exit 1
fi

if ! command -v git &>/dev/null; then
    echo "ERROR: git not found.  ->  brew install git"
    exit 1
fi

if ! command -v gh &>/dev/null; then
    echo "ERROR: gh (GitHub CLI) not found.  ->  brew install gh"
    exit 1
fi

# Docker engine via Colima (no Docker Desktop required).
if ! command -v docker &>/dev/null; then
    echo "Docker CLI not found. Installing docker client + colima via Homebrew..."
    brew install docker colima
fi

if ! command -v colima &>/dev/null; then
    echo "Colima not found. Installing via Homebrew..."
    brew install colima
fi

# Start the Colima VM if the Docker daemon isn't reachable.
if ! docker info &>/dev/null; then
    echo "Docker daemon not reachable. Starting Colima..."
    colima start
fi

if ! docker info &>/dev/null; then
    echo "ERROR: Docker daemon still not reachable after starting Colima."
    echo "  Try: colima delete && colima start"
    exit 1
fi

echo "Prerequisites OK (Docker engine via Colima)."

# 2. Clone or update defoogi
if [ -d "$DEFOOGI_DIR" ]; then
    echo "Updating defoogi source..."
    git -C "$DEFOOGI_DIR" pull
else
    echo "Cloning defoogi..."
    git clone "$DEFOOGI_REPO" "$DEFOOGI_DIR"
fi

# 3. Install defoogi script
echo "Installing defoogi to $INSTALL_DIR/defoogi..."
if [ -w "$INSTALL_DIR" ]; then
    cp "$DEFOOGI_DIR/start" "$INSTALL_DIR/defoogi"
    chmod +x "$INSTALL_DIR/defoogi"
else
    sudo cp "$DEFOOGI_DIR/start" "$INSTALL_DIR/defoogi"
    sudo chmod +x "$INSTALL_DIR/defoogi"
fi

echo "defoogi installed at $INSTALL_DIR/defoogi"

# 4. Pull the defoogi Docker image (faster than building it)
echo "Pulling defoogi Docker image (this may take a few minutes)..."
docker pull fozztexx/defoogi:latest

# 5. Create runtime directories
mkdir -p "$SCRIPT_DIR/state" "$SCRIPT_DIR/repos" "$SCRIPT_DIR/logs"

# 6. Make monitor.py executable
chmod +x "$SCRIPT_DIR/monitor.py"

echo ""
echo "=== Setup complete ==="
echo ""
echo "Next steps:"
echo "  1. Edit config.json — set your SCP destination (user, host, path)"
echo "  2. Add any additional repos to the 'repos' array in config.json"
echo "  3. Run ./install-schedule.sh to schedule daily monitoring"
echo "  4. Or run ./monitor.py manually to test"
echo ""
echo "Tip: keep the Docker engine running across reboots so the daily job works:"
echo "  brew services start colima"
