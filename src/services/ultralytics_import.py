"""The one way Ultralytics comes into the app's process.

On import it puts an opener of its own in place of Pillow's Image.open, for the whole process. At the first picture that cannot be
opened, that one has pip install a library from the internet, and then tries again (found 2027-01-01; not seen on the live app). So a
broken upload, after somebody had outlined a field, would have made the app download and run a program. It also sends anonymous
usage (the processor, the kind of task) to Google Analytics with every use. Here it is told that it is offline and installs
nothing, and Pillow's own opener is put back. HEIC photos have their own way (heic_photos).
"""

from __future__ import annotations

import os
from types import ModuleType

from PIL import Image


# Ultralytics 8.4 reads YOLO_OFFLINE as offline only when it is "true" (utils.is_online), not "1".
OFFLINE_ENV = {"YOLO_OFFLINE": "true", "YOLO_AUTOINSTALL": "False"}


def ultralytics() -> ModuleType:
    """The module, which is then in this process for good: what follows may import its parts."""
    os.environ.update(OFFLINE_ENV)
    opener = Image.open
    import ultralytics as module  # lazy: heavy optional dependency, loaded only when something is outlined

    Image.open = opener
    return module
