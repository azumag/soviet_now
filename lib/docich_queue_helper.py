"""Shared resolver for delegating queue helpers to a docich checkout."""
from __future__ import annotations

import importlib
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


def docich_package_src_dir(target: str | os.PathLike[str], module_name: str) -> Path:
    """Return the canonical ``src/`` directory for a validated docich module target.

    ``resolve_docich_helper`` validates the selected file, but package-relative
    imports also depend on the module's position below ``src/docich``.  This
    shape check prevents a same-named file elsewhere from being imported as a
    trusted canonical package module.
    """
    if not isinstance(module_name, str):
        raise ImportError("invalid docich package module name")
    parts = module_name.split(".")
    if (
        len(parts) < 2
        or parts[0] != "docich"
        or any(not part.isidentifier() for part in parts)
    ):
        raise ImportError("invalid docich package module name")
    try:
        resolved = Path(target).resolve(strict=True)
        src_dir = resolved.parents[len(parts) - 1]
        relative = resolved.relative_to(src_dir)
    except (IndexError, OSError, RuntimeError, ValueError) as exc:
        raise ImportError("docich package target has an unexpected shape") from exc
    expected = Path(*parts).with_suffix(".py")
    if src_dir.name != "src" or relative != expected:
        raise ImportError("docich package target has an unexpected shape")
    if not (src_dir / parts[0] / "__init__.py").is_file():
        raise ImportError("docich package target has no regular package initializer")
    return src_dir


def import_docich_package_module(target: str | os.PathLike[str], module_name: str) -> ModuleType:
    """Import a validated canonical module as part of the docich package.

    Package import is required for canonical modules that use relative imports.
    The imported module file must be exactly the validated target; a stale or
    foreign ``sys.modules`` entry is never accepted silently.
    """
    resolved = Path(target).resolve(strict=True)
    src_dir = docich_package_src_dir(resolved, module_name)
    src_text = str(src_dir)
    if src_text not in sys.path:
        sys.path.insert(0, src_text)
    module = importlib.import_module(module_name)
    module_file = getattr(module, "__file__", None)
    if module_file is None or Path(module_file).resolve() != resolved:
        raise ImportError("docich package import resolved to an unexpected module")
    return module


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
