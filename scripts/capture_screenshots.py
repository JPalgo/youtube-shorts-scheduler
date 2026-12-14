"""Renders the demo window headlessly and saves screenshots (used for the README).

    uv run python scripts/capture_screenshots.py docs

On Windows the offscreen Qt platform needs a font directory: set QT_QPA_FONTDIR=C:/Windows/Fonts.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SHORTS_SCHEDULER_HOME"] = tempfile.mkdtemp(prefix="shots-")

from PySide6.QtWidgets import QApplication  # noqa: E402

from shorts_scheduler.gui import theme  # noqa: E402
from shorts_scheduler.gui.app import create_window  # noqa: E402


def main(out_dir: Path) -> None:
    app = QApplication([])
    theme.apply(app)
    window, db = create_window(demo=True)
    window.resize(1280, 800)
    window.show()
    for name, tab_index in (("plan-tab", 2), ("channels-tab", 0)):
        window.tabs.setCurrentIndex(tab_index)
        for _ in range(5):
            app.processEvents()
        window.grab().save(str(out_dir / f"{name}.png"))
    db.close()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "docs"))
