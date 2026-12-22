from __future__ import annotations

import getpass
import hashlib
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys

__version__ = "0.5.0"


def main() -> None:
    if "--boot-light" in sys.argv:
        log_dir = Path(os.environ.get("ProgramData") or os.environ.get("LOCALAPPDATA") or str(Path.home())) / "Deskbar"
        file_handler: RotatingFileHandler | None = None
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(log_dir / "boot_light.log", maxBytes=250_000, backupCount=1, encoding="utf-8")
            handlers: list[logging.Handler] = [file_handler]
        except OSError:
            handlers = [logging.StreamHandler()]
        logging.basicConfig(level=logging.INFO, handlers=handlers, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
        try:
            from .startup import apply_boot_lighting

            ok = apply_boot_lighting()
            logging.getLogger(__name__).info("Boot lighting %s", "applied" if ok else "timed out without keyboard")
        finally:
            if file_handler is not None:
                logging.getLogger().removeHandler(file_handler)
                file_handler.close()
        return

    from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication
    from .app_identity import set_process_app_id
    from .audio_bt import AudioBluetoothManager
    from .config import AppConfig
    from .display_power import DisplayPowerManager
    from .rgb_engine import RGBEngine
    from .system_cleaner import SystemCleaner
    from .ui import DeskbarWindow, create_tray_icon
    from .wallpaper import WallpaperManager

    set_process_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Deskbar")
    app.setWindowIcon(create_tray_icon())
    app.setQuitOnLastWindowClosed(False)
    log_dir = (
        Path.home() / "Library" / "Logs" / "Deskbar"
        if sys.platform == "darwin"
        else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Deskbar"
    )
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "deskbar.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.excepthook = lambda typ, value, tb: logging.getLogger(__name__).error("Unhandled error", exc_info=(typ, value, tb))

    # A second launch activates the existing window; it never kills processes.
    name = "Deskbar-" + hashlib.sha256(getpass.getuser().encode()).hexdigest()[:16]
    lock = QLockFile(str(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.TempLocation)) / (name + ".lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if "--startup" in sys.argv:
            return
        socket = QLocalSocket()
        socket.connectToServer(name)
        if socket.waitForConnected(2000):
            socket.write(b"show")
            socket.waitForBytesWritten(1000)
            socket.disconnectFromServer()
        return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(name)
    if not server.listen(name):
        raise RuntimeError("Could not start the single-instance activation server")

    config = AppConfig.load()
    engine = RGBEngine(config)
    hud = DeskbarWindow(config, engine, AudioBluetoothManager(), DisplayPowerManager(), SystemCleaner(), WallpaperManager())
    def activate():
        connection = server.nextPendingConnection()
        if connection:
            connection.disconnectFromServer()
            connection.deleteLater()
        hud._show_hud()
    server.newConnection.connect(activate)
    app.aboutToQuit.connect(hud.shutdown)
    engine.start()
    hud.position_near_tray()
    if "--startup" not in sys.argv:
        hud._show_hud()
    if "--check-colors" in sys.argv:
        hud._open_page(0)
        QTimer.singleShot(100, hud._check_colors)
    try:
        app.exec()
    finally:
        hud.shutdown()
        server.close()
        lock.unlock()


if __name__ == "__main__":
    main()
