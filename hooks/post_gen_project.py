"""Finalise the generated project.

1. Install the chosen code structure (flat / layered / domain_driven) into backend/app.
2. Drop optional parts that were not selected (React frontend, unused CI config).
3. Fill every `__SECRET__` placeholder in the env files with a fresh random value.
4. Write the git-ignored LLM key files. The key is asked for here with getpass, not as a
   cookiecutter variable, so it never lands in ~/.cookiecutter_replay/.
5. Optionally check the LiteLLM endpoint: list its models and confirm the embedding size.
6. Lock Python dependencies with uv when it is available.

Only the standard library is available here: this runs before `uv sync`.
"""

import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path.cwd()
BACKEND = ROOT / "backend"
STRUCTURE = "{{ cookiecutter.project_structure }}"
USE_REACT = "{{ cookiecutter.use_react_frontend }}" == "y"
CI_TOOL = "{{ cookiecutter.ci_tool }}"
LITELLM_BASE_URL = "{{ cookiecutter.litellm_base_url }}".strip().rstrip("/")
CHAT_MODELS = {"{{ cookiecutter.default_chat_model }}", "{{ cookiecutter.title_model }}"}
EMBEDDING_MODEL = "{{ cookiecutter.embedding_model }}"
EMBEDDING_DIMENSIONS = int("{{ cookiecutter.embedding_dimensions }}")
CHECK_ENDPOINT = "{{ cookiecutter.detect_embedding_dimensions }}" == "y"

LLM_ENV_EXAMPLE = ROOT / ".envs" / ".local" / ".llm.example"
LLM_ENV_FILES = (ROOT / ".envs" / ".local" / ".llm", ROOT / ".envs" / ".production" / ".llm")
# Every file holding the embedding size. Rewritten when the endpoint reports another size.
DIMENSION_FILES = (
    ROOT / ".envs" / ".local" / ".backend",
    ROOT / ".envs" / ".production" / ".backend",
    BACKEND / "app" / "core" / "config.py",
    # The migration that creates the `vector(N)` column. It picks `halfvec` from N by itself.
    BACKEND / "alembic" / "versions" / "0003_workspaces_documents.py",
)
VECTOR_INDEX_LIMIT = 2000  # pgvector's index limit for `vector` columns
CHECK_TIMEOUT = 5  # seconds per request; the check is never fatal
# Network failures (OSError), bad JSON (ValueError) and unexpected response shapes.
CHECK_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError)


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


def launched_with_no_input() -> bool:
    """Best effort: was cookiecutter (our parent process) run with --no-input?"""
    try:
        args = subprocess.run(
            ["ps", "-o", "args=", "-p", str(os.getppid())],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "--no-input" in args.split()


def read_api_key() -> str:
    """LITELLM_API_KEY from the environment, else an interactive getpass prompt, else ""."""
    if key := os.environ.get("LITELLM_API_KEY", "").strip():
        return key
    if not LITELLM_BASE_URL or not sys.stdin.isatty() or launched_with_no_input():
        return ""
    try:
        return getpass.getpass("LiteLLM API key (input hidden, Enter to skip): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def write_llm_env_files(key: str) -> None:
    """Copy .llm.example to the git-ignored .llm files. The key only goes in the local one."""
    template = LLM_ENV_EXAMPLE.read_text()
    for path in LLM_ENV_FILES:
        text = template
        if key and path.parent.name == ".local":
            text = re.sub(
                r"^LLM_API_KEY=.*$", f"LLM_API_KEY={key}", text, count=1, flags=re.MULTILINE
            )
        path.write_text(text)
        path.chmod(0o600)


def call_endpoint(path: str, key: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        LITELLM_BASE_URL + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"}
        | ({"Authorization": f"Bearer {key}"} if key else {}),
    )
    with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT) as response:
        return json.load(response)


def describe_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} {exc.reason}"
    if isinstance(exc, urllib.error.URLError):
        return str(exc.reason)
    return str(exc) or type(exc).__name__


def rewrite_dimensions(old: int, new: int) -> None:
    pattern = re.compile(rf"^(\s*EMBEDDING_DIMENSIONS\s*(?::\s*int\s*)?=\s*){old}\b", re.MULTILINE)
    for path in DIMENSION_FILES:
        path.write_text(pattern.sub(rf"\g<1>{new}", path.read_text()))


def check_endpoint(key: str) -> None:
    """List the proxy's models and measure the embedding size. Prints warnings, never fails."""
    print(f"\nChecking LiteLLM at {LITELLM_BASE_URL} ...")
    try:
        models = sorted(m["id"] for m in call_endpoint("/v1/models", key)["data"])
    except CHECK_ERRORS as exc:
        print(f"  WARNING: could not list models ({describe_error(exc)}). Skipping the check.")
        return
    print(f"  Models: {', '.join(models) or '(none)'}")
    for model in sorted(CHAT_MODELS | {EMBEDDING_MODEL}):
        if model not in models:
            print(f"  WARNING: '{model}' is not listed by the proxy.")

    try:
        reply = call_endpoint("/v1/embeddings", key, {"model": EMBEDDING_MODEL, "input": "ping"})
        size = len(reply["data"][0]["embedding"])
    except CHECK_ERRORS as exc:
        print(f"  WARNING: test embedding failed ({describe_error(exc)}).")
        return
    if size == EMBEDDING_DIMENSIONS:
        print(f"  Embedding size {size} matches embedding_dimensions.")
        return
    rewrite_dimensions(EMBEDDING_DIMENSIONS, size)
    print(
        f"  NOTICE: '{EMBEDDING_MODEL}' returns {size} dimensions, not {EMBEDDING_DIMENSIONS}. "
        f"EMBEDDING_DIMENSIONS is now {size} in the env files, app/core/config.py and the "
        "documents migration."
    )
    if size > VECTOR_INDEX_LIMIT:
        print(
            f"  WARNING: {size} is over {VECTOR_INDEX_LIMIT}: pgvector can only index it as "
            "`halfvec`, and not at all past 4000. Consider a model with fewer dimensions."
        )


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
    key = read_api_key()
    write_llm_env_files(key)
    if CHECK_ENDPOINT and LITELLM_BASE_URL:
        check_endpoint(key)
    lock_dependencies()
    if not key:
        print(
            "\nNo LLM key was given: put it in .envs/.local/.llm "
            "(LLM_API_KEY for a proxy, or the provider keys for direct mode)."
        )
    print(
        "\nDone! Next steps:\n"
        "  cd {{ cookiecutter.project_slug }}\n"
        "  make dev\n"
        "  make create-superuser username=admin password=change-me-please\n"
    )


if __name__ == "__main__":
    main()
