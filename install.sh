#!/bin/bash
# Pasang TikTok Streak Keeper di macOS ke ~/.tiktok-streak (Windows: install.ps1).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
APP="${TIKTOK_STREAK_HOME:-$HOME/.tiktok-streak}"
PY="$(python3 -c 'import sys; print(sys.executable)')"

echo "==> Pasang ke $APP (python: $PY)"
mkdir -p "$APP/logs"
cp "$SRC/streak.py" "$APP/streak.py"
if [ ! -f "$APP/config.json" ]; then
  cp "$SRC/config.example.json" "$APP/config.json"
  echo "    config.json dibuat dari contoh (perlu diedit)"
fi

cat > "$APP/streak" <<EOF
#!/bin/bash
export TIKTOK_STREAK_HOME="$APP"
exec "$PY" "$APP/streak.py" "\$@"
EOF
chmod +x "$APP/streak"

cat <<EOF

Selesai. Langkah berikutnya:
  1) Login TikTok di Brave (sekali).
  2) Brave > View > Developer > centang "Allow JavaScript from Apple Events".
  3) edit $APP/config.json         # isi nama teman
  4) $APP/streak check             # cek izin & login
  5) $APP/streak test              # coba tanpa benar-benar kirim
  6) $APP/streak enable            # nyalakan jadwal otomatis
EOF
