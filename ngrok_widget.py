#!/usr/bin/env python3
"""
Ngrok Widget v1.1
Lightweight system-tray indicator for GNOME/top bars.

Features:
  • Single-instance (safe to run multiple times, uses QLocalSocket)
  • Multiple HTTP / TCP tunnels
  • Favorites: 1-click tunnels
  • History: last 50 URLs, easy copy
  • Native GNOME notifications (notify-send)
  • Global shortcut: Ctrl+Shift+N (via GNOME keybindings) opens new tunnel
  • Persistent config: API key, region, favorites, history
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, QTimer, Signal, Qt
from PySide6.QtGui import QAction, QClipboard, QCursor, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QSpinBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

# ---------------------------------------------------------------------------
# Wayland workaround
# ---------------------------------------------------------------------------
# Qt QSystemTrayIcon does not work natively on Wayland; force XCB plugin.
if os.environ.get("XDG_SESSION_TYPE") == "wayland" and not os.environ.get("QT_QPA_PLATFORM"):
    os.environ["QT_QPA_PLATFORM"] = "xcb"

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_DIR = Path.home() / ".config" / "ngrok-widget"
CONFIG_FILE = CONFIG_DIR / "config.json"
APP_ID = "ngrok_widget_instance"

# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_config() -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_FILE.exists():
        return json.loads(CONFIG_FILE.read_text())
    return {
        "api_key": "",
        "region": "us",
        "favorites": [],
        "history": [],
    }


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


# ---------------------------------------------------------------------------
# Native notifications (GNOME / libnotify)
# ---------------------------------------------------------------------------

class NativeNotifier:
    """Sends native notifications via notify-send; falls back to Qt tray messages."""

    def __init__(self, tray: QSystemTrayIcon) -> None:
        self._tray = tray
        self._notify_send = shutil.which("notify-send")

    def notify(self, title: str, body: str, urgent: bool = False) -> None:
        if self._notify_send:
            urgency = "critical" if urgent else "normal"
            try:
                subprocess.run(
                    [
                        self._notify_send,
                        "--app-name=Ngrok Widget",
                        f"--urgency={urgency}",
                        "--icon=network-vpn",
                        title,
                        body,
                    ],
                    capture_output=True,
                )
            except Exception:
                pass
        else:
            self._tray.showMessage(
                title,
                body,
                QSystemTrayIcon.MessageIcon.Critical
                if urgent
                else QSystemTrayIcon.MessageIcon.Information,
                4000,
            )


# ---------------------------------------------------------------------------
# Single-instance helper
# ---------------------------------------------------------------------------

class SingleInstance(QObject):
    """Ensures only one app instance runs; communicates via QLocalSocket."""

    message_received = Signal(str)

    def __init__(self, app_id: str) -> None:
        super().__init__()
        self._app_id = app_id
        self._server: Optional[QLocalServer] = None
        self._socket: Optional[QLocalSocket] = None

    def is_running(self) -> bool:
        self._socket = QLocalSocket()
        self._socket.connectToServer(self._app_id)
        return self._socket.waitForConnected(500)

    def send_message(self, msg: str) -> bool:
        if not self._socket:
            return False
        self._socket.write(msg.encode())
        self._socket.flush()
        self._socket.waitForBytesWritten(1000)
        self._socket.disconnectFromServer()
        return True

    def start_server(self) -> bool:
        QLocalServer.removeServer(self._app_id)
        self._server = QLocalServer()
        if not self._server.listen(self._app_id):
            return False
        self._server.newConnection.connect(self._on_new_connection)
        return True

    def _on_new_connection(self) -> None:
        client = self._server.nextPendingConnection()
        if client:
            client.readyRead.connect(lambda: self._on_ready_read(client))

    def _on_ready_read(self, client: QLocalSocket) -> None:
        data = client.readAll().data().decode()
        if data:
            self.message_received.emit(data)
        client.close()


# ---------------------------------------------------------------------------
# Ngrok process manager
# ---------------------------------------------------------------------------

@dataclass
class Tunnel:
    port: int
    protocol: str
    local_scheme: str = "http"
    process: Optional[subprocess.Popen] = None
    url: str = ""
    pid: Optional[int] = None
    error: str = ""


class NgrokManager(QObject):
    tunnel_started = Signal(str, str)  # url, tunnel key
    tunnel_failed = Signal(str, str)  # port, error
    tunnel_closed = Signal(str)  # port

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._tunnels: Dict[str, Tunnel] = {}
        self._api_key: str = ""
        self._region: str = "us"
        self._lock = threading.Lock()

    def set_api_key(self, key: str) -> None:
        self._api_key = key.strip()

    def set_region(self, region: str) -> None:
        self._region = region

    def _key(self, port: int, protocol: str = "http", local_scheme: str = "http") -> str:
        if protocol == "tcp":
            return f"tcp::{port}"
        return f"http:{local_scheme}:{port}"

    def _port_from_key(self, key: str) -> str:
        return key.split(":")[-1]

    def _tunnel_target(self, port: int, protocol: str, local_scheme: str) -> str:
        if protocol == "http" and local_scheme == "https":
            return f"https://localhost:{port}"
        return str(port)

    def start_tunnel(self, port: int, protocol: str = "http", local_scheme: str = "http") -> None:
        key = self._key(port, protocol, local_scheme)
        with self._lock:
            if key in self._tunnels:
                self.tunnel_failed.emit(
                    str(port), "Ya existe un túnel activo para ese puerto."
                )
                return

        if not self._api_key:
            self.tunnel_failed.emit(
                str(port), "API key de ngrok no configurada."
            )
            return

        self._configure_authtoken()

        tunnel = Tunnel(port=port, protocol=protocol, local_scheme=local_scheme)
        cmd = [
            "ngrok",
            protocol,
            self._tunnel_target(port, protocol, local_scheme),
            "--region", self._region,
            "--log", "stdout",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        except FileNotFoundError:
            self.tunnel_failed.emit(
                str(port), "ngrok no encontrado en PATH."
            )
            return

        tunnel.process = proc
        tunnel.pid = proc.pid
        with self._lock:
            self._tunnels[key] = tunnel

        thread = threading.Thread(
            target=self._read_output, args=(key, proc), daemon=True
        )
        thread.start()

    def _configure_authtoken(self) -> None:
        try:
            subprocess.run(
                ["ngrok", "config", "add-authtoken", self._api_key],
                capture_output=True,
                check=True,
            )
        except subprocess.CalledProcessError:
            pass

    def _read_output(self, key: str, proc: subprocess.Popen) -> None:
        url = ""
        error_lines: List[str] = []
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                line = line.strip()
                if not line:
                    continue
                m = re.search(r'url=(https?://[^\s]+)', line)
                if m:
                    url = m.group(1)
                    with self._lock:
                        tunnel = self._tunnels.get(key)
                        if tunnel:
                            tunnel.url = url
                    self.tunnel_started.emit(url, key)
                if "lvl=err" in line or "lvl=crit" in line:
                    error_lines.append(line)
        except Exception as exc:
            error_lines.append(str(exc))
        finally:
            with self._lock:
                tunnel = self._tunnels.pop(key, None)
            if tunnel and not url:
                err = "\n".join(error_lines[-3:]) or "Túnel cerrado o error desconocido."
                self.tunnel_failed.emit(self._port_from_key(key), err)
            self.tunnel_closed.emit(self._port_from_key(key))

    def stop_tunnel(self, port: int, protocol: str = "http", local_scheme: str = "http") -> None:
        key = self._key(port, protocol, local_scheme)
        with self._lock:
            tunnel = self._tunnels.pop(key, None)
        if tunnel and tunnel.process:
            tunnel.process.terminate()
            try:
                tunnel.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel.process.kill()

    def stop_all(self) -> None:
        with self._lock:
            items = list(self._tunnels.items())
            self._tunnels.clear()
        for _, tunnel in items:
            if tunnel and tunnel.process:
                tunnel.process.terminate()
                try:
                    tunnel.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    tunnel.process.kill()

    def active_tunnels(self) -> List[Tunnel]:
        with self._lock:
            return list(self._tunnels.values())

    def is_active(self, port: int, protocol: str, local_scheme: str = "http") -> bool:
        return self._key(port, protocol, local_scheme) in self._tunnels


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------

class TunnelDialog(QDialog):
    def __init__(self, protocol: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.protocol = protocol
        self.setWindowTitle("Nuevo túnel Web" if protocol == "http" else "Nuevo túnel TCP")
        self.setMinimumWidth(380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        title = QLabel("Nuevo túnel Web" if protocol == "http" else "Nuevo túnel TCP")
        title.setObjectName("title")
        subtitle = QLabel(
            "Elige cómo ngrok debe conectarse a tu servicio local."
            if protocol == "http"
            else "Expone un puerto TCP local usando ngrok."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(12)

        self.scheme_combo = QComboBox()
        self.scheme_combo.addItems(["http", "https"])
        if protocol == "http":
            form.addRow("Backend local", self.scheme_combo)
        else:
            self.scheme_combo.setVisible(False)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(8080 if protocol == "http" else 22)
        self.port_spin.setAccelerated(True)
        form.addRow("Puerto", self.port_spin)
        layout.addLayout(form)

        help_text = QLabel(
            "HTTPS local ejecuta: ngrok http https://localhost:PUERTO"
            if protocol == "http"
            else "Ejemplo: usa 22 para SSH o el puerto TCP de tu servicio."
        )
        help_text.setObjectName("help")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        open_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        open_button.setText("Abrir túnel")
        open_button.setObjectName("primary")
        open_button.setIcon(QIcon())
        cancel_button.setText("Cancelar")
        cancel_button.setObjectName("secondary")
        cancel_button.setIcon(QIcon())
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.setStyleSheet(
            """
            QDialog { background: #f4faff; color: #0b2f4a; }
            QLabel { color: #1565a9; }
            QLabel#title { font-size: 21px; font-weight: 700; color: #0b4f86; }
            QLabel#subtitle { color: #2f6f99; }
            QLabel#help {
                color: #0d47a1;
                background: #e3f2fd;
                border: 1px solid #bbdefb;
                border-radius: 10px;
                padding: 10px;
            }
            QComboBox, QSpinBox {
                background: #ffffff;
                color: #0b2f4a;
                border: 1px solid #90caf9;
                border-radius: 8px;
                padding: 7px;
                min-height: 28px;
            }
            QComboBox:focus, QSpinBox:focus { border: 2px solid #2196f3; }
            QComboBox::drop-down {
                border: 0;
                width: 28px;
            }
            QPushButton {
                background: #e3f2fd;
                color: #0d47a1;
                border: 0;
                border-radius: 9px;
                padding: 8px 14px;
            }
            QPushButton:hover { background: #bbdefb; }
            QPushButton#primary, QPushButton:default {
                background: #2196f3;
                color: white;
                font-weight: 600;
            }
            QPushButton#primary:hover, QPushButton:default:hover { background: #1976d2; }
            QPushButton#secondary {
                background: #edf7ff;
                color: #1565a9;
            }
            QPushButton#secondary:hover { background: #d8efff; }
            """
        )

    def values(self) -> tuple[int, str, str]:
        local_scheme = self.scheme_combo.currentText() if self.protocol == "http" else "http"
        return self.port_spin.value(), self.protocol, local_scheme


# ---------------------------------------------------------------------------
# Tray Widget
# ---------------------------------------------------------------------------

class NgrokWidget(QSystemTrayIcon):
    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.app = app
        self.config = load_config()

        # Hidden widget used as parent for all modal dialogs.
        # Without a parent, QInputDialog / QMessageBox are invisible
        # or show behind other windows in system-tray-only apps.
        self._dialog_parent = QWidget()
        self._dialog_parent.setWindowFlags(
            self._dialog_parent.windowFlags() | Qt.WindowType.Tool
        )
        self._dialog_parent.hide()

        self.manager = NgrokManager()
        self.manager.set_api_key(self.config.get("api_key", ""))
        self.manager.set_region(self.config.get("region", "us"))

        self.notifier = NativeNotifier(self)

        self.manager.tunnel_started.connect(self._on_tunnel_started)
        self.manager.tunnel_failed.connect(self._on_tunnel_failed)
        self.manager.tunnel_closed.connect(self._on_tunnel_closed)

        self.setIcon(self._load_icon())
        self.setToolTip("Ngrok Widget — Sin túneles activos")

        self.menu = QMenu()
        self.setContextMenu(self.menu)
        self._build_menu()

        self.activated.connect(self._on_activated)

    def _load_icon(self) -> QIcon:
        icon = QIcon.fromTheme("network-vpn")
        if icon.isNull():
            icon = QIcon.fromTheme("network-wired")
        if icon.isNull():
            # Fallback to bundled SVG icon
            icon_path = SCRIPT_DIR / "icon.svg"
            if icon_path.exists():
                icon = QIcon(str(icon_path))
        if icon.isNull():
            icon = QIcon()
        return icon

    def _build_menu(self, force: bool = False) -> None:
        if self.menu.isVisible() and not force:
            self._update_tooltip()
            return

        self.menu.clear()
        active = self.manager.active_tunnels()

        # --- Active tunnels ---
        if active:
            for t in active:
                local = f"{t.local_scheme.upper()} local" if t.protocol == "http" else "TCP"
                label = f"{local} {t.port} — {t.url or '…'}"
                act = QAction(label, self.menu)
                if t.url:
                    act.triggered.connect(
                        lambda _c=False, u=t.url: self._copy_url(u)
                    )
                else:
                    act.setEnabled(False)
                self.menu.addAction(act)
            self.menu.addSeparator()
            stop_all = QAction("Detener todos", self.menu)
            stop_all.triggered.connect(self._stop_all)
            self.menu.addAction(stop_all)
        else:
            none = QAction("Sin túneles activos", self.menu)
            none.setEnabled(False)
            self.menu.addAction(none)

        self.menu.addSeparator()

        # --- Favorites ---
        favs = self.config.get("favorites", [])
        if favs:
            fav_menu = QMenu("Favoritos", self.menu)
            for fav in favs:
                name = fav.get("name", f"{fav['port']}")
                port = fav["port"]
                protocol = fav.get("protocol", "http")
                local_scheme = fav.get("local_scheme", "http")
                is_active = self.manager.is_active(port, protocol, local_scheme)
                kind = local_scheme.upper() if protocol == "http" else protocol.upper()
                label = (
                    f"{'● ' if is_active else '○ '}{name} "
                    f"({kind} {port})"
                )
                act = QAction(label, fav_menu)
                if is_active:
                    act.triggered.connect(
                        lambda _c=False, p=port, pr=protocol, s=local_scheme: self._stop_tunnel(p, pr, s)
                    )
                else:
                    act.triggered.connect(
                        lambda _c=False, p=port, pr=protocol, s=local_scheme: self.manager.start_tunnel(p, pr, s)
                    )
                fav_menu.addAction(act)
            self.menu.addMenu(fav_menu)
            self.menu.addSeparator()

        # --- New tunnels ---
        new_web = QAction("Nuevo túnel Web…", self.menu)
        new_web.triggered.connect(lambda: self._ask_tunnel("http"))
        self.menu.addAction(new_web)

        new_tcp = QAction("Nuevo túnel TCP…", self.menu)
        new_tcp.triggered.connect(lambda: self._ask_tunnel("tcp"))
        self.menu.addAction(new_tcp)

        self.menu.addSeparator()

        # --- History ---
        history = self.config.get("history", [])
        if history:
            hist_menu = QMenu("Historial", self.menu)
            for entry in history[:10]:
                url = entry.get("url", "")
                port = entry.get("port", "?")
                protocol = entry.get("protocol", "http")
                local_scheme = entry.get("local_scheme", "http")
                kind = local_scheme.upper() if protocol == "http" else "TCP"
                ts = entry.get("timestamp", "")[:10]
                label = f"{kind} {port} ({ts}) — {url[:40]}"
                act = QAction(label, hist_menu)
                act.triggered.connect(
                    lambda _c=False, u=url: self._copy_url(u)
                )
                hist_menu.addAction(act)
            self.menu.addMenu(hist_menu)
            self.menu.addSeparator()

        # --- Settings ---
        cfg = QAction("Configuración…", self.menu)
        cfg.triggered.connect(self._open_config)
        self.menu.addAction(cfg)

        about = QAction("Acerca de", self.menu)
        about.triggered.connect(self._show_about)
        self.menu.addAction(about)

        self.menu.addSeparator()
        quit = QAction("Salir", self.menu)
        quit.triggered.connect(self._quit)
        self.menu.addAction(quit)

        self._update_tooltip()

    def _update_tooltip(self) -> None:
        active = self.manager.active_tunnels()
        if active:
            lines = [
                f"{(t.local_scheme.upper() if t.protocol == 'http' else 'TCP')} {t.port} → {t.url or '…'}"
                for t in active
            ]
            self.setToolTip("Ngrok Widget\n" + "\n".join(lines))
        else:
            self.setToolTip("Ngrok Widget — Sin túneles activos")

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._build_menu(force=True)
            self.menu.popup(QCursor.pos())

    def _ask_tunnel(self, protocol: str) -> None:
        # Defer to exit the QMenu event loop before showing a modal dialog.
        QTimer.singleShot(0, lambda: self._ask_tunnel_impl(protocol))

    def _ask_tunnel_impl(self, protocol: str) -> None:
        dialog = TunnelDialog(protocol, self._dialog_parent)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            port, protocol, local_scheme = dialog.values()
            self.manager.start_tunnel(port, protocol, local_scheme)

    def _stop_all(self) -> None:
        self.manager.stop_all()
        self._build_menu()

    def _stop_tunnel(self, port: int, protocol: str, local_scheme: str = "http") -> None:
        self.manager.stop_tunnel(port, protocol, local_scheme)
        self._build_menu()

    def _on_tunnel_started(self, url: str, key: str) -> None:
        protocol, local_scheme, port = key.split(":")
        local_scheme = local_scheme or "tcp"
        self._add_history(url, int(port), protocol, local_scheme)
        self._build_menu()
        kind = local_scheme.upper() if protocol == "http" else "TCP"
        self.notifier.notify(
            "Ngrok Widget",
            f"Túnel {kind} iniciado en puerto {port}:\n{url}",
        )

    def _on_tunnel_failed(self, port: str, error: str) -> None:
        self._build_menu()
        self.notifier.notify(
            "Ngrok Widget — Error",
            f"Puerto {port}:\n{error}",
            urgent=True,
        )

    def _on_tunnel_closed(self, port: str) -> None:
        self._build_menu()

    def _copy_url(self, text: str) -> None:
        cb = QApplication.clipboard()
        if cb:
            cb.setText(text)
            self.notifier.notify("Ngrok Widget", f"URL copiada:\n{text}")

    def _add_history(self, url: str, port: int, protocol: str, local_scheme: str) -> None:
        history = self.config.get("history", [])
        entry = {
            "url": url,
            "port": port,
            "protocol": protocol,
            "local_scheme": local_scheme,
            "timestamp": datetime.now().isoformat(),
        }
        history.insert(0, entry)
        self.config["history"] = history[:50]
        save_config(self.config)

    def _open_config(self) -> None:
        menu = QMenu()
        api_act = QAction("Cambiar API key…", menu)
        api_act.triggered.connect(self._change_api_key)
        menu.addAction(api_act)

        reg_act = QAction(f"Región: {self.manager._region}", menu)
        reg_act.triggered.connect(self._change_region)
        menu.addAction(reg_act)

        fav_act = QAction("Editar favoritos…", menu)
        fav_act.triggered.connect(self._edit_favorites)
        menu.addAction(fav_act)

        clear_hist = QAction("Limpiar historial", menu)
        clear_hist.triggered.connect(self._clear_history)
        menu.addAction(clear_hist)

        menu.exec(QCursor.pos())

    def _change_api_key(self) -> None:
        key, ok = QInputDialog.getText(
            self._dialog_parent,
            "API key de ngrok",
            "Ingresa tu authtoken:",
            QLineEdit.EchoMode.Password,
            self.config.get("api_key", ""),
        )
        if ok:
            self.config["api_key"] = key.strip()
            save_config(self.config)
            self.manager.set_api_key(self.config["api_key"])
            self.notifier.notify("Configuración", "API key guardada.")

    def _change_region(self) -> None:
        regions = ["us", "eu", "ap", "au", "sa", "jp", "in"]
        current = self.config.get("region", "us")
        idx = regions.index(current) if current in regions else 0
        region, ok = QInputDialog.getItem(
            self._dialog_parent,
            "Región de ngrok",
            "Selecciona región:",
            regions,
            idx,
            False,
        )
        if ok:
            self.config["region"] = region
            save_config(self.config)
            self.manager.set_region(region)
            self.notifier.notify(
                "Configuración", f"Región cambiada a {region}."
            )

    def _edit_favorites(self) -> None:
        text = json.dumps(
            self.config.get("favorites", []), indent=2, ensure_ascii=False
        )
        new_text, ok = QInputDialog.getMultiLineText(
            self._dialog_parent,
            "Editar favoritos",
            "Formato JSON (name, port, protocol, local_scheme opcional):",
            text,
        )
        if ok:
            try:
                favs = json.loads(new_text)
                if not isinstance(favs, list):
                    raise ValueError
                self.config["favorites"] = favs
                save_config(self.config)
                self.notifier.notify("Configuración", "Favoritos actualizados.")
            except Exception:
                QMessageBox.critical(self._dialog_parent, "Error", "JSON inválido.")

    def _clear_history(self) -> None:
        self.config["history"] = []
        save_config(self.config)
        self.notifier.notify("Configuración", "Historial limpiado.")

    def _show_about(self) -> None:
        QMessageBox.about(
            self._dialog_parent,
            "Ngrok Widget",
            "<b>Ngrok Widget</b> v1.1<br>"
            "Gestor de túneles ngrok para la barra superior.<br><br>"
            "• Clic en un túnel activo para copiar su URL.<br>"
            "• Web: backend local HTTP o HTTPS.<br>"
            "• Favoritos: abre túneles frecuentes con 1 clic.<br>"
            "• Historial: accede a URLs recientes.<br>"
            "• Atajo: Ctrl+Shift+N para nuevo túnel.<br><br>"
            "Hecho por ontos desde Chile &lt;3",
        )

    def _quit(self) -> None:
        self.manager.stop_all()
        self.app.quit()

    def handle_message(self, msg: str) -> None:
        if msg == "new-tunnel":
            self._ask_tunnel("http")
        elif msg == "toggle":
            self._on_activated(QSystemTrayIcon.ActivationReason.Trigger)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Ngrok Widget")
    parser.add_argument(
        "--new-tunnel", action="store_true", help="Abre diálogo de nuevo túnel"
    )
    parser.add_argument(
        "--toggle", action="store_true", help="Muestra el menú"
    )
    args = parser.parse_args()

    msg = ""
    if args.new_tunnel:
        msg = "new-tunnel"
    elif args.toggle:
        msg = "toggle"

    single = SingleInstance(APP_ID)
    if single.is_running():
        if msg:
            single.send_message(msg)
        sys.exit(0)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print(
            "No hay soporte de bandeja del sistema en este entorno.",
            file=sys.stderr,
        )
        sys.exit(1)

    if not single.start_server():
        print("No se pudo iniciar el servidor local.", file=sys.stderr)
        sys.exit(1)

    widget = NgrokWidget(app)
    single.message_received.connect(widget.handle_message)
    widget.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
