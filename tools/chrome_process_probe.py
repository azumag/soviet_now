"""Diagnostic: list Chrome/Chromium processes as ``ps`` reports them.

Prints each matching line twice: once from plain ``ps -Ao pid=,command=``
(command truncated to the terminal width) and once with ``-ww`` (full
command line), so a truncated match can be told apart from a real one.

Formerly ``test_cleanup.py`` at the repository root.  Its name matched
pytest's ``test_*.py`` pattern and its body ran at import time, so collecting
the suite from the root executed ``ps`` (#138).  It is not a test; it lives
in ``tools/`` under a non-test name and only runs from ``main()``.

Usage: python3 tools/chrome_process_probe.py
"""

import subprocess


def get_ps(wide=False):
    command = ["ps", "-Ao", "pid=,command="]
    if wide:
        command.append("-ww")
    proc = subprocess.run(command, capture_output=True, text=True)
    return proc.stdout.splitlines()


def main():
    for label, lines in (("PS1", get_ps()), ("PS2", get_ps(wide=True))):
        for line in lines:
            if "Google Chrome" in line or "Chromium" in line:
                print("{0} Chrome:".format(label), line[:200])


if __name__ == "__main__":
    main()
