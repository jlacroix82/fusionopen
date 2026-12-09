"""Allow `python -m fusionopen`."""

import sys

from .cli import main

sys.exit(main())
