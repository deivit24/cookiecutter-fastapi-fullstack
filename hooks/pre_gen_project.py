"""Validate cookiecutter answers before anything is generated."""

import re
import sys

PROJECT_SLUG = "{{ cookiecutter.project_slug }}"
LITELLM_BASE_URL = "{{ cookiecutter.litellm_base_url }}".strip()
EMBEDDING_DIMENSIONS = "{{ cookiecutter.embedding_dimensions }}".strip()
MAX_UPLOAD_MB = "{{ cookiecutter.max_upload_mb }}".strip()
USE_RERANKER = "{{ cookiecutter.use_reranker }}" == "y"
RERANK_MODEL = "{{ cookiecutter.rerank_model }}".strip()

# pgvector can index `vector` up to 2000 dimensions and `halfvec` up to 4000.
VECTOR_INDEX_LIMIT = 2000
HALFVEC_INDEX_LIMIT = 4000

errors: list[str] = []

if not re.fullmatch(r"[a-z][a-z0-9_]*", PROJECT_SLUG):
    errors.append(
        f"project_slug '{PROJECT_SLUG}' must be lowercase letters, digits and "
        "underscores, starting with a letter."
    )

if LITELLM_BASE_URL and not re.match(r"https?://[^/\s]+", LITELLM_BASE_URL):
    errors.append(
        f"litellm_base_url '{LITELLM_BASE_URL}' must start with http:// or https:// "
        "(or be blank to call providers directly)."
    )

if not EMBEDDING_DIMENSIONS.isdigit() or int(EMBEDDING_DIMENSIONS) == 0:
    errors.append(f"embedding_dimensions '{EMBEDDING_DIMENSIONS}' must be a positive integer.")
elif int(EMBEDDING_DIMENSIONS) > HALFVEC_INDEX_LIMIT:
    errors.append(
        f"embedding_dimensions {EMBEDDING_DIMENSIONS} is over {HALFVEC_INDEX_LIMIT}, which "
        "pgvector cannot index. Ask the model for fewer dimensions or pick another model."
    )
elif int(EMBEDDING_DIMENSIONS) > VECTOR_INDEX_LIMIT:
    print(
        f"WARNING: embedding_dimensions {EMBEDDING_DIMENSIONS} is over {VECTOR_INDEX_LIMIT}, "
        "so embeddings will be stored as `halfvec` (half precision) to stay indexable."
    )

if not MAX_UPLOAD_MB.isdigit() or int(MAX_UPLOAD_MB) == 0:
    errors.append(f"max_upload_mb '{MAX_UPLOAD_MB}' must be a positive integer.")

if USE_RERANKER and not RERANK_MODEL:
    errors.append("use_reranker is 'y' but rerank_model is blank.")

if errors:
    for error in errors:
        print(f"ERROR: {error}")
    sys.exit(1)
