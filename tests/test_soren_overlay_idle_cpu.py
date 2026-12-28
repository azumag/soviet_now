"""Shell-side idle-CPU contracts for the delegated unified overlay worker."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "generate_soren_overlay.sh"
STATUS = ROOT / "show_status.sh"


class SorenOverlayIdleCpuContracts(unittest.TestCase):
    def test_parent_directories_are_created_once_before_render_loop(self):
        text = GEN.read_text(encoding="utf-8")
        setup_pos = text.index("_ensure_overlay_dirs() {")
        render_pos = text.index("render_once() {")
        self.assertLess(setup_pos, render_pos)
        setup = text[setup_pos:render_pos]
        self.assertIn('mkdir -p "${_overlay_dirs[@]}"', setup)
        self.assertIn("_OVERLAY_DIRS_READY=1", setup)
        self.assertIn("_ensure_overlay_dirs", text[render_pos:])
        render = text.split("render_once() {", 1)[1]
        self.assertNotIn('dirname "$out_file"', render)
        self.assertNotIn("chmod 644 ", render)

    def test_watch_loop_is_one_long_lived_interpreter(self):
        text = GEN.read_text(encoding="utf-8")
        self.assertNotIn("<<'PY'", text)
        self.assertIn('python3 lib/overlay_soren_render_entry.py serve "$interval"', text)
        self.assertIn('python3 lib/overlay_soren_render_entry.py once "${_OVERLAY_ARGS[@]}"', text)
        self.assertNotIn('sleep "$interval"', text)
        start_all = (ROOT / "start_all.sh").read_text(encoding="utf-8")
        self.assertIn("generate_soren_overlay[.]sh[ \\t]+watch", start_all)
        self.assertIn("./generate_soren_overlay.sh watch 2", start_all)

    def test_watch_stops_the_renderer_with_the_worker(self):
        text = GEN.read_text(encoding="utf-8")
        watch = text.split("watch)", 1)[1].split("start)", 1)[0]
        self.assertIn("python3 lib/overlay_soren_render_entry.py serve", watch)
        self.assertIn("_overlay_render_pid=$!", watch)
        self.assertIn("trap '_overlay_stop_renderer' TERM INT EXIT", watch)
        self.assertIn('wait "$_overlay_render_pid"', watch)
        self.assertIn('SOREN_OVERLAY_PARENT_PID="$$"', text)
        self.assertIn("_overlay_stop_renderer() {", text)

    def test_show_status_skips_duplicate_viewer_chat_refresh_when_renderer_owns_it(self):
        status = STATUS.read_text(encoding="utf-8")
        self.assertIn('"${SHOW_STATUS_SKIP_VIEWER_CHAT_REFRESH:-0}" != "1"', status)


if __name__ == "__main__":
    unittest.main()
