"""Repository-wide pytest guard: test collection must have no side effects.

Collection imports every test module.  A module that runs a process, opens a
network connection or writes into the checkout at import time does so even
for ``pytest --collect-only``, and it does so against the real checkout and
runtime data (issue #138: the old root ``test_cleanup.py`` ran ``ps`` on
import).  This guard makes such a module fail collection instead of acting.

Why an audit hook (PEP 578) and not monkeypatching ``subprocess.run`` etc.:
audit events fire for every entry point (``subprocess``, ``os.system``,
``os.posix_spawn``, ``pathlib.Path.write_text``, ``os.open``...) including ones
reached through third-party code, so there is no list of wrappers to keep in
sync.  Audit hooks cannot be removed, so the hook stays installed and only
acts while ``_ACTIVE`` is set, i.e. inside ``pytest_collection``.  Tests are
still free to spawn processes or write files while they *run*.

Each violation is both blocked (the hook raises, so the process is never
started and the file is never written) and recorded.  Recording matters
because a module may swallow the exception with ``except Exception``; the
recorded list still fails the session after collection.
"""

import os
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# Events that start a process.  ``os.fork`` covers multiprocessing's fork
# start method; ``os.exec`` and ``os.spawn`` cover the os.exec*/os.spawn*
# families.
_PROCESS_EVENTS = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
        "os.spawn",
        "os.exec",
        "os.fork",
        "os.forkpty",
    }
)

# Events that reach the network.  ``getaddrinfo`` is included because a DNS
# lookup is already network traffic, before any ``connect``.
_NETWORK_EVENTS = frozenset({"socket.connect", "socket.getaddrinfo"})

# Path-mutating events whose first argument is the path that changes.  The
# ``open`` event is handled separately because a read-only open is allowed.
_PATH_EVENTS = frozenset(
    {
        "os.remove",
        "os.rename",
        "os.mkdir",
        "os.rmdir",
        "os.symlink",
        "os.link",
        "os.truncate",
        "shutil.rmtree",
    }
)

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

# Directories Python and pytest themselves write into during import and
# collection (bytecode caches, assertion-rewrite caches).  Writes there are
# not side effects of the test code.
_ALLOWED_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache"})

_ACTIVE = False
_VIOLATIONS = []


class CollectionSideEffectError(RuntimeError):
    """Raised inside a test module that has a side effect at import time."""


def _repo_path(path):
    """Return ``path`` as an absolute path if it lies in the checkout, else None.

    Writes outside the checkout (for example to a fresh ``tempfile``
    directory) are not what #138 protects against, so they are allowed.
    """
    if isinstance(path, int) or path is None:
        # A file descriptor: the path was checked when it was opened.
        return None
    try:
        absolute = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    if os.path.commonpath([absolute, _REPO_ROOT]) != _REPO_ROOT:
        return None
    relative = os.path.relpath(absolute, _REPO_ROOT)
    if _ALLOWED_DIR_NAMES.intersection(relative.split(os.sep)):
        return None
    return absolute


def _is_write_open(args):
    """Tell whether an ``open`` audit event opens for writing.

    ``open()`` reports its mode string (and flags 0); ``os.open`` and the
    underlying ``FileIO`` report the OS flags.  Either one marks a write.
    """
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
        return True
    return isinstance(flags, int) and bool(flags & _WRITE_FLAGS)


def _describe(event, args):
    if event in _PROCESS_EVENTS:
        return "starts a process ({0}: {1!r})".format(event, args[:2])
    if event in _NETWORK_EVENTS:
        return "uses the network ({0}: {1!r})".format(event, args[-1] if event == "socket.connect" else args[:2])
    if event == "open":
        if not _is_write_open(args):
            return None
        target = _repo_path(args[0])
        return None if target is None else "writes into the checkout ({0})".format(target)
    if event in _PATH_EVENTS:
        target = _repo_path(args[0])
        if target is None and event in {"os.rename", "os.symlink", "os.link"} and len(args) > 1:
            target = _repo_path(args[1])
        return None if target is None else "changes the checkout ({0}: {1})".format(event, target)
    return None


def _audit(event, args):
    if not _ACTIVE:
        return
    description = _describe(event, args)
    if description is None:
        return
    _VIOLATIONS.append(description)
    raise CollectionSideEffectError(
        "test collection must have no side effects, but this import " + description
    )


sys.addaudithook(_audit)


@pytest.hookimpl(wrapper=True)
def pytest_collection(session):
    global _ACTIVE
    del _VIOLATIONS[:]
    _ACTIVE = True
    try:
        result = yield
    finally:
        _ACTIVE = False
    if _VIOLATIONS:
        raise pytest.UsageError(
            "test collection had side effects (see #138):\n  "
            + "\n  ".join(_VIOLATIONS)
        )
    return result
