"""Entry point for the single-file `fo` executable built with PyInstaller."""

import sys

from fusionopen.cli import main

if __name__ == "__main__":
    sys.exit(main())
