"""Creates the Qt application and the main window."""

import ctypes
import logging
import os
import sys

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from .config import AppConfig
from .logging_config import setup_logging
from .main_window import MainWindow, create_app_icon


def run(is_tv_child: bool = False):
    # Initialize application logging, stream redirection, and unhandled exception safety hooks
    setup_logging()

    # Ensure crisp high-DPI scaling and Windows taskbar icon grouping
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("hikview.nvr.viewer.1.0.3")
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("HikView")
    app.setOrganizationName("HikView")

    # Set application-level window icon so taskbar, alt-tab, and pinned shortcuts display it properly
    icon_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app_icon.ico")
    app.setWindowIcon(QIcon(icon_path) if os.path.exists(icon_path) else create_app_icon())

    config = AppConfig.load()
    window = MainWindow(config, tv_child=is_tv_child)
    window.show()
    if config.tv_mode:
        window.start_tv_mode()

    exit_code = app.exec()
    # Configuration is already saved in closeEvent. Exit directly so a camera thread still blocked
    # in a network call cannot crash the shutdown.
    logging.shutdown()
    os._exit(exit_code)
