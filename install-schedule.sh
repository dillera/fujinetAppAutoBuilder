#!/usr/bin/env bash
# install-schedule.sh - Install a daily launchd job on macOS
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="com.dillernet.autoFnProjectBuilder"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
PYTHON=$(command -v python3)

# Default: run at 6:00 AM daily
HOUR=6
MINUTE=0

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${LABEL}</string>

    <key>ProgramArguments</key>
    <array>
        <string>${PYTHON}</string>
        <string>${SCRIPT_DIR}/monitor.py</string>
    </array>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>${HOUR}</integer>
        <key>Minute</key>
        <integer>${MINUTE}</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>${SCRIPT_DIR}/logs/launchd-stdout.log</string>

    <key>StandardErrorPath</key>
    <string>${SCRIPT_DIR}/logs/launchd-stderr.log</string>

    <key>WorkingDirectory</key>
    <string>${SCRIPT_DIR}</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
        <key>HOME</key>
        <string>${HOME}</string>
    </dict>
</dict>
</plist>
EOF

# Unload first in case it was already installed
launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"

echo "Scheduled daily build monitor at ${HOUR}:$(printf '%02d' $MINUTE) local time"
echo "Plist: $PLIST_PATH"
echo ""
echo "Useful commands:"
echo "  launchctl unload $PLIST_PATH    # disable"
echo "  launchctl start $LABEL          # run now"
echo "  tail -f $SCRIPT_DIR/logs/launchd-stdout.log"
