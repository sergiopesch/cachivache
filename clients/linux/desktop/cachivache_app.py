"""Entry point for `cachivache-app` (see cachivache_desktop/app.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cachivache_desktop.app import main  # noqa: E402

sys.exit(main())
