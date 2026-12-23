"""Model catalog shipped with the package.

``models/*.yaml`` holds one file per model. It is package data so that an
installed server can read the catalog without a repository checkout.
"""

from pathlib import Path

MODELS_DIR = Path(__file__).parent / "models"
