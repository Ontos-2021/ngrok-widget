# Ngrok Widget

Widget ligero para la barra superior de Linux/GNOME que permite gestionar túneles ngrok con un solo clic desde la bandeja del sistema.

## Características

- **Múltiples túneles simultáneos**: Web con backend local HTTP/HTTPS y túneles TCP
- **Favoritos** — guarda túneles frecuentes y ábrelos con 1 clic
- **Historial** — las últimas 50 URLs generadas, listas para copiar
- **Notificaciones nativas** de GNOME (libnotify)
- **Atajo de teclado global** `Ctrl+Shift+N` para abrir un nuevo túnel
- **Diálogo visual propio** para crear túneles Web/TCP sin depender de los diálogos básicos de Qt
- **Single-instance** — puedes ejecutar el script varias veces y no se duplicará
- **Configuración persistente** — API key, región, favoritos e historial se guardan en `~/.config/ngrok-widget/config.json`

## Requisitos

- Python 3.10+
- PySide6
- ngrok instalado en PATH
- GNOME con `ubuntu-appindicators` o cualquier entorno con bandeja del sistema
- `notify-send` opcional para notificaciones nativas

## Instalación

```bash
git clone https://github.com/Ontos-2021/ngrok-widget.git
cd ngrok-widget
./install.sh
```

Esto:
- Instala `PySide6` si falta
- Registra el lanzador en `~/.config/autostart`
- Registra el atajo de teclado `Ctrl+Shift+N` en GNOME
- Agrega el lanzador al menú de aplicaciones

## Uso

### Desde la bandeja del sistema

Haz clic en el icono azul que aparece en la barra superior.

- **Clic en un túnel activo** → copia la URL al portapapeles
- **Favoritos** → lista de túneles predefinidos; clic para iniciar/detener
- **Nuevo túnel Web** → elige backend local `http` o `https`, luego introduce el puerto local
- **Nuevo túnel TCP** → introduce el puerto local
- **Configuración** → cambia tu API key, región, favoritos o limpia el historial
- **Acerca de** → muestra la información del proyecto y la firma del autor

### Atajo de teclado

- `Ctrl+Shift+N` → abre el diálogo de nuevo túnel Web (funciona incluso si la app está en segundo plano)

### Desde terminal

```bash
python3 ngrok_widget.py                # Inicia el widget
python3 ngrok_widget.py --new-tunnel   # Abre diálogo si ya corre
python3 ngrok_widget.py --toggle       # Muestra el menú si ya corre
```

## HTTP vs HTTPS local

`ngrok http 3000` expone normalmente una URL publica HTTPS aunque tu app local sea HTTP. El modo **HTTPS local** sirve cuando tu servicio local ya corre con TLS, por ejemplo `https://localhost:8443`.

En ese caso el widget ejecuta internamente:

```bash
ngrok http https://localhost:8443
```

## Formato de favoritos

Ve a **Configuración → Editar favoritos…**. El formato es un array JSON:

```json
[
  {"name": "React Dev", "port": 3000, "protocol": "http"},
  {"name": "API HTTPS", "port": 8443, "protocol": "http", "local_scheme": "https"},
  {"name": "SSH", "port": 22, "protocol": "tcp"}
]
```

Campos soportados:

- `name`: nombre visible en el menú
- `port`: puerto local
- `protocol`: `http` o `tcp`
- `local_scheme`: `http` o `https` para túneles Web; opcional, por defecto `http`

## Solución de problemas

### No aparece el icono en GNOME

Verifica que la extensión de indicadores esté activa:

```bash
gnome-extensions list --enabled | grep -i appindicator
```

En Ubuntu suele venir como `ubuntu-appindicators@ubuntu.com`.

### El diálogo no aparece

El widget usa un widget padre oculto para evitar que los diálogos Qt queden detrás de otras ventanas. Si actualizaste desde una versión anterior, cierra el widget desde **Salir** y vuelve a abrirlo.

### Sesiones Wayland

El script detecta Wayland y fuerza el plugin XCB de Qt porque `QSystemTrayIcon` no funciona de forma fiable en Wayland puro.

### El menú parpadea o se cierra solo

Versiones anteriores reconstruían el menú cada pocos segundos. La versión actual solo refresca el menú cuando cambia algo real, evitando ese parpadeo.

## Archivos

- `ngrok_widget.py` — Aplicación principal
- `ngrok-widget.desktop` — Lanzador de escritorio
- `install.sh` — Script de instalación
- `icon.svg` — Icono del indicador
- `requirements.txt` — Dependencias de Python

## Licencia

MIT

Hecho por ontos desde Chile <3
