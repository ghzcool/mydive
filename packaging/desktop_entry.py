"""PyInstaller entry point for the MyDive Windows desktop application."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    if "--selfcheck" in sys.argv:
        from mydive.selfcheck import run_selfcheck

        raise SystemExit(run_selfcheck())
    from mydive.cli import main

    argv = ["desktop"] + (["--settings"] if "--settings" in sys.argv else [])
    raise SystemExit(main(argv))
