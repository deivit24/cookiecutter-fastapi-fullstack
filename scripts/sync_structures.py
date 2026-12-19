"""Generate the `flat` and `domain_driven` code structures from `layered`.

The layered structure is the single source of truth. Edit files there, then run:

    uv run --with ruff python scripts/sync_structures.py

Every file in `_structures/layered` must be listed in MAPPING below (or IGNORED),
and must only use absolute `from app.x.y import z` imports.
"""

import ast
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STRUCTURES = ROOT / "{{cookiecutter.project_slug}}" / "backend" / "_structures"
LAYERED = STRUCTURES / "layered"

# layered path -> (domain_driven path, flat path). Flat files listed in merge order.
MAPPING: dict[str, tuple[str, str]] = {
    "models/user.py": ("domains/users/models.py", "models.py"),
    "models/auth.py": ("domains/auth/models.py", "models.py"),
    "models/workspace.py": ("domains/workspaces/models.py", "models.py"),
    "models/document.py": ("domains/documents/models.py", "models.py"),
    "models/conversation.py": ("domains/chat/models.py", "models.py"),
    "schemas/user.py": ("domains/users/schemas.py", "schemas.py"),
    "schemas/auth.py": ("domains/auth/schemas.py", "schemas.py"),
    "schemas/llm.py": ("domains/llm/schemas.py", "schemas.py"),
    "schemas/workspace.py": ("domains/workspaces/schemas.py", "schemas.py"),
    "schemas/document.py": ("domains/documents/schemas.py", "schemas.py"),
    "schemas/conversation.py": ("domains/chat/schemas.py", "schemas.py"),
    "schemas/chat.py": ("domains/chat/schemas.py", "schemas.py"),
    "repositories/user.py": ("domains/users/repository.py", "repositories.py"),
    "repositories/refresh_token.py": ("domains/auth/repository.py", "repositories.py"),
    "repositories/workspace.py": ("domains/workspaces/repository.py", "repositories.py"),
    "repositories/document.py": ("domains/documents/repository.py", "repositories.py"),
    "repositories/chunk.py": ("domains/documents/repository.py", "repositories.py"),
    "repositories/conversation.py": ("domains/chat/repository.py", "repositories.py"),
    "repositories/message.py": ("domains/chat/repository.py", "repositories.py"),
    "repositories/feedback.py": ("domains/chat/repository.py", "repositories.py"),
    "tasks/auth.py": ("domains/auth/tasks.py", "tasks.py"),
    "tasks/workspaces.py": ("domains/workspaces/tasks.py", "tasks.py"),
    "tasks/documents.py": ("domains/documents/tasks.py", "tasks.py"),
    "tasks/chat.py": ("domains/chat/tasks.py", "tasks.py"),
    "services/llm.py": ("domains/llm/service.py", "services.py"),
    "services/workspace.py": ("domains/workspaces/service.py", "services.py"),
    "services/auth.py": ("domains/auth/service.py", "services.py"),
    "services/user.py": ("domains/users/service.py", "services.py"),
    "services/document.py": ("domains/documents/service.py", "services.py"),
    # Under documents, not chat: the search endpoint uses it too, and it only needs chunks.
    "services/retrieval.py": ("domains/documents/retrieval.py", "services.py"),
    "services/prompt.py": ("domains/chat/prompt.py", "services.py"),
    "services/export.py": ("domains/chat/export.py", "services.py"),
    "services/conversation.py": ("domains/chat/service.py", "services.py"),
    "services/chat.py": ("domains/chat/service.py", "services.py"),
    "api/deps.py": ("domains/auth/deps.py", "deps.py"),
    "api/routes/auth.py": ("domains/auth/router.py", "routes.py"),
    "api/routes/users.py": ("domains/users/router.py", "routes.py"),
    "api/routes/llm.py": ("domains/llm/router.py", "routes.py"),
    "api/routes/workspaces.py": ("domains/workspaces/router.py", "routes.py"),
    "api/routes/documents.py": ("domains/documents/router.py", "routes.py"),
    "api/routes/conversations.py": ("domains/chat/router.py", "routes.py"),
    "seed.py": ("seed.py", "seed.py"),
    "wiring.py": ("wiring.py", "wiring.py"),
}
# Package __init__ files that only exist in the layered layout.
IGNORED = {
    "models/__init__.py",
    "schemas/__init__.py",
    "repositories/__init__.py",
    "services/__init__.py",
    "tasks/__init__.py",
    "api/__init__.py",
    "api/routes/__init__.py",
}

DDD_PACKAGES = {
    "domains/__init__.py": "Business domains. Each one owns its models, schemas, data access, "
    "logic and routes.",
    "domains/users/__init__.py": "Users: profiles and account administration.",
    "domains/auth/__init__.py": "Authentication: registration, email verification, tokens, "
    "password reset.",
    "domains/llm/__init__.py": "LLM: model catalogue and endpoint health (calls: app.core.llm).",
    "domains/workspaces/__init__.py": "Workspaces: members, roles, invites, `require_role`.",
    "domains/documents/__init__.py": "Documents: uploads, ingestion (extract, chunk, embed), "
    "retrieval, cleanup.",
    "domains/chat/__init__.py": "Chat: conversations, branches, streaming (SSE), titles, "
    "summaries, feedback, export.",
}

FLAT_DOCSTRINGS = {
    "models.py": "Database tables (SQLModel, table=True).",
    "schemas.py": "Request / response bodies (Pydantic).",
    "repositories.py": "Data access: the only module that builds SQL queries.",
    "tasks.py": "Celery tasks.",
    "services.py": "Business logic. Services own transactions (commit) and dispatch tasks.",
    "deps.py": "FastAPI dependencies: current user, superuser.",
    "routes.py": "HTTP routes. No business rules here.",
}


def module_name(rel_path: str) -> str:
    return "app." + rel_path.removesuffix(".py").replace("/", ".")


def split_module(source: str) -> tuple[str | None, list[ast.ImportFrom | ast.Import], str]:
    """Return (docstring, top-level imports, body without docstring and imports)."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    drop: set[int] = set()
    docstring = None
    imports: list[ast.ImportFrom | ast.Import] = []
    for index, node in enumerate(tree.body):
        is_doc = (
            index == 0
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )
        if is_doc or isinstance(node, ast.Import | ast.ImportFrom):
            if is_doc:
                docstring = node.value.value  # type: ignore[attr-defined]
            else:
                imports.append(node)  # type: ignore[arg-type]
            assert node.end_lineno is not None
            drop.update(range(node.lineno - 1, node.end_lineno))
    body = "".join(line for i, line in enumerate(lines) if i not in drop).strip("\n")
    return docstring, imports, body


def rewrite_imports(
    imports: list[ast.ImportFrom | ast.Import], target: str, module_map: dict[str, str]
) -> list[str]:
    out = []
    for node in imports:
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app."):
            if node.module in module_map:
                new_module = module_map[node.module]
                if new_module == target:
                    continue  # now lives in the same file
                node = ast.ImportFrom(module=new_module, names=node.names, level=0)
        elif isinstance(node, ast.Import) and any(a.name.startswith("app.") for a in node.names):
            sys.exit(f"Use `from app.x import y`, not `import app.x` (in {target})")
        out.append(ast.unparse(node))
    return out


def render(docstring: str | None, imports: list[str], bodies: list[str]) -> str:
    parts = []
    if docstring:
        parts.append(f'"""{docstring}"""')
    if imports:
        parts.append("\n".join(dict.fromkeys(imports)))
    parts.extend(bodies)
    return "\n\n\n".join(parts) + "\n"


def build(kind: str) -> None:
    index = 0 if kind == "domain_driven" else 1
    module_map = {module_name(src): module_name(dst[index]) for src, dst in MAPPING.items()}
    # Layered package __init__ re-exports are not part of the contract.
    out_dir = STRUCTURES / kind
    shutil.rmtree(out_dir, ignore_errors=True)

    grouped: dict[str, list[str]] = defaultdict(list)
    for src, dst in MAPPING.items():
        grouped[dst[index]].append(src)

    for target_path, sources in grouped.items():
        target = module_name(target_path)
        docstrings, imports, bodies = [], [], []
        for src in sources:
            docstring, nodes, body = split_module((LAYERED / src).read_text())
            docstrings.append(docstring)
            imports.extend(rewrite_imports(nodes, target, module_map))
            bodies.append(body)
        docstring = FLAT_DOCSTRINGS.get(target_path, docstrings[0]) if kind == "flat" else docstrings[0]
        dest = out_dir / target_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(render(docstring, imports, bodies))

    if kind == "domain_driven":
        for path, doc in DDD_PACKAGES.items():
            (out_dir / path).write_text(f'"""{doc}"""\n')

    def ruff(*args: str) -> None:
        options = ["--isolated", "--line-length", "100", "--config",
                   "lint.isort.known-first-party=['app']"]
        subprocess.run(["ruff", args[0], *options, *args[1:], str(out_dir)], check=True)

    ruff("check", "--select", "I,F401", "--fix", "--quiet")
    ruff("format", "--quiet")
    ruff("check", "--select", "F")  # undefined names, redefinitions...
    print(f"wrote {out_dir.relative_to(ROOT)}")


def main() -> None:
    files = {p.relative_to(LAYERED).as_posix() for p in LAYERED.rglob("*.py")}
    unknown = files - MAPPING.keys() - IGNORED
    if unknown:
        sys.exit(f"Add these layered files to MAPPING in {__file__}: {sorted(unknown)}")
    for kind in ("domain_driven", "flat"):
        build(kind)


if __name__ == "__main__":
    main()
