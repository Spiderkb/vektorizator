#!/usr/bin/env bash
# Namestitev Vektorizatorja (Debian/Ubuntu/Mint). Zaženi:  bash namesti.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== Sistemski paketi (tkinter, potrace, predogled SVG) =="
sudo apt-get install -y python3-tk python3-venv potrace librsvg2-bin

echo "== Python okolje =="
python3 -m venv --system-site-packages "$DIR/.venv"
"$DIR/.venv/bin/pip" install --upgrade pip >/dev/null
"$DIR/.venv/bin/pip" install --ignore-installed vtracer pillow tkinterdnd2 numpy scipy

echo "== Bližnjica v meniju =="
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/vektorizator.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Vektorizator
Comment=JPG/PNG v SVG
Exec="$DIR/.venv/bin/python" "$DIR/vektorizator.py" %F
Icon=image-x-generic
Terminal=false
Categories=Graphics;
MimeType=image/jpeg;image/png;
EOF

echo
echo "Končano. Zagon:  $DIR/.venv/bin/python $DIR/vektorizator.py"
