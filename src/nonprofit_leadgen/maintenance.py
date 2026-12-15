"""Protected, persistent deployment gate. Unconfigured local runs are unaffected."""
import os
from pathlib import Path


def active():
    filename = os.environ.get('LEAD_GENERATOR_MAINTENANCE_FILE')
    if not filename:
        return False
    path = Path(filename)
    try:
        # Missing/unreadable gate directory is a configuration failure, not permission
        # to write. The host owns this directory; the container mounts it read-only.
        if not path.parent.is_dir() or not os.access(path.parent, os.R_OK | os.X_OK):
            return True
        return path.exists()
    except OSError:
        return True
