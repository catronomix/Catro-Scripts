# Checkout root shared by every moved script
"""Absolute checkout root, independent of the current working directory."""

import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
