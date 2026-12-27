"""
Entry point for HikView — Standalone Windows Live Viewer for
HiLook by Hikvision NVR-104H-D/4P and Hikvision IP Cameras.
"""

import sys

from hikview import tv_mode


def main():
    is_tv_child = tv_mode.CHILD_FLAG in sys.argv
    if not is_tv_child and tv_mode.is_enabled():
        # Only one supervisor: a second start (for example shortcut plus autostart) does nothing.
        # The application itself is loaded only in the child process
        lock = tv_mode.acquire_single_instance()
        if lock is not None:
            tv_mode.log_to_file()
            tv_mode.supervise()
        return

    from hikview.app import run

    run(is_tv_child)


if __name__ == "__main__":
    main()
