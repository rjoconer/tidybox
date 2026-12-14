from __future__ import annotations

import multiprocessing

from tidybox.tray import launch_tray


def main() -> None:
    multiprocessing.freeze_support()
    launch_tray()


if __name__ == "__main__":
    main()
