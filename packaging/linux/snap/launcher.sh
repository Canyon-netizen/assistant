#!/bin/bash
# Snap launcher for Assistant

export PYTHONPATH="$SNAP/lib/python3.10/site-packages:$PYTHONPATH"
export QT_QPA_PLATFORM="xcb;wayland"
export QT_PLUGIN_PATH="$SNAP/usr/lib/qt6/plugins:$SNAP/usr/lib/python3.10/dist-packages/PyQt6/Qt6/plugins:$QT_PLUGIN_PATH"
export XDG_DATA_DIRS="$SNAP/usr/share:$XDG_DATA_DIRS"
export XDG_CONFIG_DIRS="$SNAP/etc/xdg:$XDG_CONFIG_DIRS"
export GDK_BACKEND="x11,wayland"
export WEBKIT_DISABLE_COMPOSITING_MODE=1

exec python3 -m app.app "$@"
