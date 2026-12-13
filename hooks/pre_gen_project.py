"""Validate cookiecutter answers before anything is generated."""

import re
import sys

PROJECT_SLUG = "{{ cookiecutter.project_slug }}"

if not re.fullmatch(r"[a-z][a-z0-9_]*", PROJECT_SLUG):
    print(
        f"ERROR: project_slug '{PROJECT_SLUG}' must be lowercase letters, digits and "
        "underscores, starting with a letter."
    )
    sys.exit(1)
