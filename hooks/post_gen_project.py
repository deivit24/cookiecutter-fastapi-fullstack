"""Finalise the generated project.

1. Install the chosen code structure (flat / layered / domain_driven) into backend/app.
2. Drop optional parts that were not selected (React frontend, unused CI config).
3. Fill every `__SECRET__` placeholder in the env files with a fresh random value.
4. Lock Python dependencies with uv when it is available.
"""

import secrets
import shutil
import subprocess
from pathlib import Path

ROOT = Path.cwd()
BACKEND = ROOT / "backend"
STRUCTURE = "{{ cookiecutter.project_structure }}"
USE_REACT = "{{ cookiecutter.use_react_frontend }}" == "y"
CI_TOOL = "{{ cookiecutter.ci_tool }}"


def install_structure() -> None:
    structures = BACKEND / "_structures"
    chosen = structures / STRUCTURE
    for src in chosen.rglob("*"):
        if src.is_file():
            dest = BACKEND / "app" / src.relative_to(chosen)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(src, dest)
    shutil.rmtree(structures)


def remove_frontend() -> None:
    shutil.rmtree(ROOT / "frontend", ignore_errors=True)


def remove_unused_ci() -> None:
    if CI_TOOL != "github":
        shutil.rmtree(ROOT / ".github", ignore_errors=True)
    if CI_TOOL != "gitlab":
        (ROOT / ".gitlab-ci.yml").unlink(missing_ok=True)


def fill_secrets() -> None:
    for env_file in (ROOT / ".envs").rglob(".*"):
        if not env_file.is_file():
            continue
        text = env_file.read_text()
        while "__SECRET__" in text:
            text = text.replace("__SECRET__", secrets.token_urlsafe(32), 1)
        env_file.write_text(text)


def lock_dependencies() -> None:
    if shutil.which("uv") is None:
        print("uv not found: skipping `uv lock` (run `make lock` later).")
        return
    try:
        subprocess.run(["uv", "lock", "--quiet"], cwd=BACKEND, check=True, timeout=300)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"`uv lock` failed ({exc}); run `make lock` later.")


def main() -> None:
    install_structure()
    if not USE_REACT:
        remove_frontend()
    remove_unused_ci()
    fill_secrets()
    lock_dependencies()
    print(
        "\nDone! Next steps:\n"
        "  cd {{ cookiecutter.project_slug }}\n"
        "  make dev\n"
        "  make create-superuser username=admin password=change-me-please\n"
    )


if __name__ == "__main__":
    main()
