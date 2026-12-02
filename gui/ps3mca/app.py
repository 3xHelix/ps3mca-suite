"""Command line entry point."""

import argparse
import os
import signal
import sys

from . import APP_NAME, guard


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ps3mca-suite", description="Manage PlayStation 2 and PS1 memory cards.")
    ap.add_argument("images", nargs="*", help="image files to open")
    ap.add_argument("--demo", action="store_true", help="use built-in demo cards; no hardware, no files")
    ap.add_argument("--tool", metavar="PATH", help="ps3mca-cli to use")
    ap.add_argument("--driver", metavar="PATH", help="ps3mca-fuse to use")
    ap.add_argument("--no-hardware", action="store_true", help="never access the card adaptor")
    a = ap.parse_args(argv)
    guard.no_hardware = a.no_hardware
    for var, v in (("PS3MCA_TOOL", a.tool), ("PS3MCA_FUSE", a.driver)):
        if v:
            os.environ[var] = os.path.abspath(v)

    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox
    from .env import DemoEnv, RealEnv
    from .settings import Settings, config_dir
    from .studio import Studio
    from .ui import icons
    from .ui.main import MainWindow
    from .ui.theme import T

    if os.name == "nt":
        # Windows' own TLS: Qt's OpenSSL backend loads the first libssl-3-x64.dll on PATH, which may be another
        # program's incompatible copy (Git for Windows ships one).
        try:
            from PySide6.QtNetwork import QSslSocket
            if "schannel" in QSslSocket.availableBackends():
                QSslSocket.setActiveBackend("schannel")
        except ImportError:
            pass
    app = QApplication(sys.argv[:1])
    app.setApplicationName("ps3mca-suite")
    app.setApplicationDisplayName("")
    app.setDesktopFileName("ps3mca-suite")
    settings = Settings(persist=not a.demo)
    T.reduce_motion = settings.reduce_motion
    T.set_accent(settings.accent)
    T.apply(app)
    app.setWindowIcon(icons.app_icon())

    lock = None
    if not a.demo:
        base = os.environ.get("XDG_RUNTIME_DIR") or config_dir()
        os.makedirs(base, exist_ok=True)
        lock = QLockFile(os.path.join(base, "ps3mca-suite.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(100):
            QMessageBox.information(None, APP_NAME, f"{APP_NAME} is already running.")
            return 1

    env = DemoEnv(settings) if a.demo else RealEnv(settings)
    studio = Studio(settings, env)
    win = MainWindow(studio)

    def hook(t, e, tb):
        sys.__excepthook__(t, e, tb)
        studio.write_log("error", f"Internal error: {t.__name__}: {e}")
    sys.excepthook = hook

    # Ctrl+C and SIGTERM take the normal, safe path: asked, refused or deferred.
    for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if s is not None:
            signal.signal(s, lambda *_: QTimer.singleShot(0, win.close))
    wake = QTimer()
    wake.timeout.connect(lambda: None)
    wake.start(300)
    # Session logout must not end the process in the middle of a write.
    app.setQuitOnLastWindowClosed(False)
    win.closing_done.connect(app.quit)

    def commit(manager):
        op = studio.op
        if op is not None and op.critical:
            manager.cancel()
            win.close()
    app.commitDataRequest.connect(commit)

    win.show()
    studio.start(watch=not a.no_hardware)
    if a.demo:
        for p in env.world.images:
            studio.open_image(p)
        win.sidebar.select(studio.hw)
    for p in a.images:
        win.open_path(p)
    if guard.testing() and os.environ.get("PS3MCA_SUITE_QUIT_MS"):
        QTimer.singleShot(int(os.environ["PS3MCA_SUITE_QUIT_MS"]), win.close)
    rc = app.exec()
    if lock:
        lock.unlock()
    return rc
