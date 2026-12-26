"""Shared resolver for delegating queue helpers to a docich checkout."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import stat
import sys
from types import ModuleType
from typing import Mapping


DEFAULT_DOCICH_ROOT = "/home/ubuntu/docich"


def resolve_docich_helper(
    filename: str,
    *,
    local_file: str | os.PathLike[str],
    env: Mapping[str, str] | None = None,
    default_root: str | os.PathLike[str] = DEFAULT_DOCICH_ROOT,
    subdir: tuple[str, ...] = ("src", "docich"),
) -> Path | None:
    """Return the validated docich helper path, or None for local fallback."""
    if not isinstance(filename, str):
        return None
    if (
        not filename
        or filename in (".", "..")
        or ".." in filename
        or "\0" in filename
        or "/" in filename
        or "\\" in filename
        or Path(filename).is_absolute()
    ):
        return None

    if not isinstance(subdir, tuple) or not subdir:
        return None
    for part in subdir:
        if (
            not isinstance(part, str)
            or not part
            or part in (".", "..")
            or "\0" in part
            or "/" in part
            or "\\" in part
            or Path(part).is_absolute()
            or os.path.isabs(part)
        ):
            return None

    environ = os.environ if env is None else env
    if "DOCICH_ROOT" in environ:
        root_raw = environ["DOCICH_ROOT"]
    else:
        root_raw = os.fspath(default_root) if default_root is not None else ""
    if not root_raw or not root_raw.strip() or "\0" in root_raw:
        return None

    try:
        root = Path(root_raw).resolve(strict=True)
        if not root.is_dir():
            return None
        candidate = root.joinpath(*subdir, filename)
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None

    if not resolved.is_relative_to(root):
        return None

    try:
        st = resolved.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or not (st.st_mode & 0o444):
        return None
    if not os.access(resolved, os.R_OK):
        return None

    try:
        local = Path(local_file).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        same_file = os.path.samefile(resolved, local)
    except OSError:
        same_file = False
    if resolved == local or same_file:
        return None
    return resolved


def load_docich_module(target: Path, *, module_name: str) -> ModuleType:
    """Load a selected docich helper; loading errors are intentionally explicit."""
    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load docich helper: {target}")
    module = importlib.util.module_from_spec(spec)
    # dataclasses and typing helpers inspect sys.modules[cls.__module__]
    # during class creation.  Register the module for the duration of exec,
    # while preserving this loader's existing fresh-copy semantics.
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        if sys.modules.get(module_name) is module:
            sys.modules.pop(module_name, None)
    return module


def export_docich_symbols(namespace: dict, module: ModuleType) -> None:
    """Copy public and single-underscore helper symbols into a shim namespace."""
    for name, value in vars(module).items():
        if name.startswith("__") and name.endswith("__"):
            continue
        namespace[name] = value
