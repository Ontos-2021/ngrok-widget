#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Install Python deps if needed
if ! python3 -c "import PySide6.QtWidgets" 2>/dev/null; then
    echo "Instalando PySide6…"
    pip3 install PySide6
fi

# Copy .desktop to autostart so it appears in the top bar on login
mkdir -p "$HOME/.config/autostart"
sed "s|%SCRIPT_DIR%|$SCRIPT_DIR|g" "$SCRIPT_DIR/ngrok-widget.desktop" > "$HOME/.config/autostart/ngrok-widget.desktop"

# Also add to applications menu so user can launch it manually
mkdir -p "$HOME/.local/share/applications"
sed "s|%SCRIPT_DIR%|$SCRIPT_DIR|g" "$SCRIPT_DIR/ngrok-widget.desktop" > "$HOME/.local/share/applications/ngrok-widget.desktop"

# Register Ctrl+Shift+N global shortcut in GNOME
python3 - "$HOME" "$SCRIPT_DIR" <<'PY'
import subprocess, sys, os

home = sys.argv[1]
script_dir = sys.argv[2]
path = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/ngrok-widget-new-tunnel/"
base = "org.gnome.settings-daemon.plugins.media-keys"
scheme = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"

def gset(schema_path, key, value):
    subprocess.run(["gsettings", "set", schema_path, key, value], check=True)

def get_current():
    out = subprocess.run(
        ["gsettings", "get", base, "custom-keybindings"],
        capture_output=True, text=True, check=True
    )
    val = out.stdout.strip()
    if val == "@as []":
        return []
    val = val.strip()[1:-1]
    return [x.strip().strip("'") for x in val.split(",") if x.strip()]

current = get_current()
if path not in current:
    current.append(path)
    formatted = "[" + ", ".join(f"'{x}'" for x in current) + "]"
    gset(base, "custom-keybindings", formatted)

gset(f"{scheme}:{path}", "name", "Ngrok Widget - Nuevo túnel")
gset(f"{scheme}:{path}", "command", f"python3 {script_dir}/ngrok_widget.py --new-tunnel")
gset(f"{scheme}:{path}", "binding", "<Control><Shift>n")
print("Atajo de teclado Ctrl+Shift+N registrado en GNOME.")
PY

echo "✅ Ngrok Widget instalado."
echo "   • Se ejecutará automáticamente al iniciar sesión."
echo "   • Para probarlo ahora: python3 $SCRIPT_DIR/ngrok_widget.py"
