import os
from pathlib import Path


def resolve_safe_path(base_dir: Path, target: str) -> Path:
    """Resolve `target` relative to `base_dir` and reject any escape attempt.

    Uses `os.path.commonpath()` on resolved canonical paths so that `../`,
    absolute paths, symlinks pointing outside `base_dir`, and sibling-prefix
    bypasses (e.g. `uploads` vs `uploads_evil`) are all rejected.
    """
    if "\x00" in target:
        raise PermissionError("Path contiene bytes nulos no permitidos")

    base_resolved = base_dir.resolve()
    candidate = (base_resolved / target).resolve()
    if os.path.commonpath([str(base_resolved), str(candidate)]) != str(base_resolved):
        raise PermissionError("Path fuera del directorio permitido")
    return candidate
