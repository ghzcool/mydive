"""Console-less launcher for the MyDive Windows desktop app.

Run with the project's pythonw.exe, for example:
    .venv\\Scripts\\pythonw.exe scripts\\mydive-desktop.pyw
"""

from mydive.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["desktop"]))
