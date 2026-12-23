"""Stock Desk - read-only desktop stock analysis widget.

This package never places, modifies or cancels orders. See README.md.
"""

import os

# numpy and scipy each reserve a work buffer per processor thread when they load (about 1.6 GB together on a
# 32-thread machine). The matrices here are tiny, so one thread is enough. Must be set before numpy is imported.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.1.0"
