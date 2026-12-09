"""OC Optimize desktop application.

    python -m oc_optimize_gui                     simulated session (default until a GPU is chosen)
    python -m oc_optimize_gui --simulate rtx4070  simulated read-only board
    python -m oc_optimize_gui --gpu GPU-…         physical GPU, read-only telemetry; backend jobs supervised
    python -m oc_optimize_gui --render DIR        render every page offscreen to PNG (no window, no GPU)
"""

import argparse
import os
import sys
import time
from pathlib import Path


def parse(argv=None):
    p = argparse.ArgumentParser(prog="oc-optimize-gui", description="OC Optimize desktop application")
    p.add_argument("--simulate", nargs="?", const="rtx3070-fe", metavar="PRESET",
                   help="Simulated device preset (rtx3070-fe, rtx3070-partner, rtx3080-fe, rtx4070)")
    p.add_argument("--gpu", help="Exact UUID of a physical NVIDIA GPU (read-only telemetry)")
    p.add_argument("--nvoc", type=Path, help="nvoc-cli.exe (defaults to the installed bundle)")
    p.add_argument("--driver", help="Driver version the backend should require (default: the measured one)")
    p.add_argument("--work", type=Path, help="GUI data folder (default %%LOCALAPPDATA%%\\OC_Optimize\\gui)")
    p.add_argument("--light", action="store_true", help="Light theme")
    p.add_argument("--render", type=Path, metavar="DIR", help="Render each page to PNG offscreen and exit")
    p.add_argument("--render-seconds", type=float, default=12, help="Simulated seconds before rendering")
    p.add_argument("--scale", type=float, default=1.0, help="Render scale factor (high-DPI check)")
    p.add_argument("--size", default="1360x820", help="Render window size WxH (logical pixels)")
    p.add_argument("--jobhost", action="store_true", help=argparse.SUPPRESS)
    return p.parse_known_args(argv)


def build_session(args):
    from .session import Session, data_dir, simulated_session
    from .services.device import NvocDevice

    if args.gpu:
        from oc_optimize.native import resolve_tools

        from .session import INSTALLED

        nvoc = args.nvoc or resolve_tools()[0]
        if nvoc is None:
            raise SystemExit("nvoc-cli was not found; install the native bundle or pass --nvoc")
        device = NvocDevice(nvoc, args.gpu, driver_version=args.driver)
        journals = {"Hardware journal": INSTALLED / "local" / "windows.sqlite3"}
        profiles = sorted(p for p in (INSTALLED / "local").glob("profiles*") if p.is_dir())
        return Session(device, work=args.work or data_dir(), journals=journals, profile_dirs=profiles)
    # A render is for documentation: only the work folder, never the installed app's own journal or profiles.
    return simulated_session(args.simulate or "rtx3070-fe", work=args.work, installed_data=not args.render)


def render(window, app, session, out, seconds):
    """Feed simulated samples (no waiting), then grab each page."""
    from .pages.history import HistoryPage

    out.mkdir(parents=True, exist_ok=True)
    clock = [time.monotonic()]
    device = session.device
    if hasattr(device, "clock"):
        device.clock = lambda: clock[0]
        device.start = clock[0]
        for i in range(int(seconds * 2)):
            clock[0] += 0.5
            session.buffer.append(device.sample())
        session.poller.sampled.emit(session.buffer.latest())
    paths = []
    from .main_window import PAGES

    for index in range(len(PAGES)):
        window.select_page(index)
        page = window.stack.currentWidget()
        if isinstance(page, HistoryPage) and page.model.rowCount() and not page.table.selectionModel().hasSelection():
            page.table.selectRow(0)
        for _ in range(3):
            app.processEvents()
        if session.buffer.latest() is not None:
            session.poller.sampled.emit(session.buffer.latest())
            app.processEvents()
        name = PAGES[index][0].lower()
        path = out / f"{index + 1:02d}-{name}.png"
        window.grab().save(str(path))
        paths.append(path)
        if hasattr(page, "_set_mode"):  # Optimize: also the other view, then restore
            current = page.stack.currentIndex()
            page._set_mode(1 - current, save=False)
            for _ in range(3):
                app.processEvents()
            other = "advanced" if current == 0 else "guided"
            path = out / f"{index + 1:02d}b-{name}-{other}.png"
            window.grab().save(str(path))
            paths.append(path)
            page._set_mode(current, save=False)
    return paths


def main(argv=None):
    args, rest = parse(argv)
    if args.jobhost:
        from .jobhost import main as host_main

        return host_main(rest)
    if os.name == "nt":
        import subprocess

        import oc_optimize.nvoc

        # The windowed app has no console: its read-only NVOC telemetry calls
        # must not each open a console window.
        oc_optimize.nvoc.SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW
    if args.render:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        if fonts.is_dir():
            os.environ.setdefault("QT_QPA_FONTDIR", str(fonts))
        if args.scale != 1.0:
            os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QMessageBox

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([sys.argv[0], *rest])
    app.setApplicationName("OC Optimize")
    app.setOrganizationName("OC Optimize")
    from . import theme

    dark = not args.light
    if not args.light and not args.render:
        scheme = app.styleHints().colorScheme()
        dark = scheme != Qt.ColorScheme.Light
    theme.apply(app, dark=dark)
    try:
        session = build_session(args)
    except Exception as exc:  # DeviceError carries the backend's reason
        detail = getattr(exc, "detail", "")
        if args.render:
            print(f"OC Optimize GUI: {exc} {detail}", file=sys.stderr)
            return 1
        QMessageBox.critical(None, "OC Optimize could not open the GPU",
                             f"{exc}\n\n{detail}\n\nStart without --gpu for a simulated session.")
        return 1
    from .main_window import MainWindow

    window = MainWindow(session)
    if args.render:
        window.resize(*(int(v) for v in args.size.lower().split("x")))
        window.show()
        paths = render(window, app, session, args.render, args.render_seconds)
        for path in paths:
            print(path)
        window.close()
        return 0
    window.restore_window()
    window.show()
    session.poller.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
