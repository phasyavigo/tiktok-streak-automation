#!/bin/bash
# Install TikTok Streak Keeper on macOS into ~/.tiktok-streak (Windows: install.ps1).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
APP="${TIKTOK_STREAK_HOME:-$HOME/.tiktok-streak}"
PY="$(python3 -c 'import sys; print(sys.executable)')"

echo "==> Installing into $APP (python: $PY)"
mkdir -p "$APP/logs"
cp "$SRC/streak.py" "$APP/streak.py"
if [ ! -f "$APP/config.json" ]; then
  cp "$SRC/config.example.json" "$APP/config.json"
  echo "    created config.json from the example (edit it)"
fi

cat > "$APP/streak" <<EOF
#!/bin/bash
export TIKTOK_STREAK_HOME="$APP"
exec "$PY" "$APP/streak.py" "\$@"
EOF
chmod +x "$APP/streak"

cat <<EOF

Done. Next steps:
  1) Log in to TikTok in Brave (once).
  2) Brave > View > Developer > check "Allow JavaScript from Apple Events".
  3) edit $APP/config.json         # add your friends' names
  4) $APP/streak check             # check permissions & login
  5) $APP/streak test              # try it without actually sending
  6) $APP/streak enable            # turn on the automatic schedule
EOF
