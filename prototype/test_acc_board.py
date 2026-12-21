#!/usr/bin/env python3
"""ACC 工作台测试：待处理聚合/补丁展示/HTML 转义，以及本地只读 HTTP 服务。"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.request

import acc_board
from test_acc_observe import CANCELLED, ObserverTestCase


class BoardWorkbenchTestCase(ObserverTestCase):
    def _seed(self):
        self.run_acc("agent", "add", "--id", "workbuddy", "--name", "WorkBuddy")
        self.run_acc("agent", "add", "--id", "workai", "--name", "WorkAI", "--role", "both")
        self.run_acc("work", "create", "--title", "<script>alert(1)</script>",
                     "--goal", "目标 <b>XSS</b>", "--reviewer", "reviewer")
        self.run_acc("session", "register", "--agent", "workbuddy", "--title", CANCELLED, "--ref", CANCELLED)
        self.run_acc("attempt", "start", "--work", "W-1", "--session", "S-1")
        self.observe("--auto-handoff", "--request-approval")

    def test_dashboard_attention_patches_and_escaping(self):
        self._seed()
        version_dir = self.root / "5.5.0"
        version_dir.mkdir()
        target = self.root / "app.bin"
        target.write_text("patched", encoding="utf-8")
        script = self.root / "fix.py"
        script.write_text("# fix\n", encoding="utf-8")
        self.run_acc("patch", "add", "--agent", "workai", "--name", "demo-fix", "--target", str(target),
                     "--baseline-version", "5.5.0", "--version-marker", str(version_dir),
                     "--patch-script", str(script), "--format", "json")
        target.write_text("overwritten", encoding="utf-8")
        self.run_acc("patch", "check", "--format", "json")

        data = json.loads(self.run_acc("board", "--format", "json"))
        self.assertEqual(data["counts"]["work_items"], 1)
        self.assertEqual(data["counts"]["pending_approvals"], 1)
        self.assertEqual(data["counts"]["patches"], 1)
        self.assertEqual(data["counts"]["invalid_patches"], 1)
        self.assertEqual(data["patches"][0]["id"], "P-1")
        kinds = [a["kind"] for a in data["attention"]]
        self.assertIn("approval", kinds)
        self.assertIn("patch", kinds)
        patch_items = [a for a in data["attention"] if a["kind"] == "patch"]
        self.assertTrue(patch_items)
        self.assertEqual(patch_items[0]["id"], "P-1")
        self.assertEqual(patch_items[0]["tab"], "patches")

        html_out = self.run_acc("board")
        self.assertIn("<!doctype html>", html_out)
        self.assertIn("ACC 工作台", html_out)
        self.assertIn("需要你处理", html_out)
        self.assertIn("本地补丁账本", html_out)
        self.assertIn("P-1", html_out)
        self.assertIn("AP-1", html_out)
        self.assertIn('data-live="0"', html_out)
        self.assertIn("静态快照", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertNotIn("http://", html_out)
        self.assertNotIn("https://", html_out)

        out_file = self.root / "board.html"
        written = self.run_acc("board", "--work", "W-1", "--output", str(out_file))
        self.assertIn(str(out_file.resolve()), written)
        scoped = out_file.read_text(encoding="utf-8")
        self.assertIn("W-1", scoped)
        self.assertIn("范围：W-1", scoped)

    def test_board_serve_endpoints_refresh_and_readonly(self):
        self._seed()
        old_db = os.environ.get("ACC_DB")
        os.environ["ACC_DB"] = str(self.db)
        server = acc_board.make_server("127.0.0.1", 0, limit=5, interval=7)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def get(path):
            with urllib.request.urlopen(base + path, timeout=5) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read().decode("utf-8")

        try:
            status, ctype, body = get("/")
            self.assertEqual(status, 200)
            self.assertIn("text/html", ctype)
            self.assertIn("ACC 工作台", body)
            self.assertIn('data-live="1"', body)
            self.assertIn('data-interval="7"', body)
            self.assertIn("自动刷新", body)

            status, ctype, body = get("/api/board")
            self.assertEqual(status, 200)
            self.assertIn("application/json", ctype)
            data = json.loads(body)
            self.assertEqual(data["counts"]["work_items"], 1)
            self.assertEqual(data["counts"]["pending_approvals"], 1)

            status, ctype, body = get("/partial?limit=5")
            self.assertEqual(status, 200)
            self.assertNotIn("<!doctype html>", body)
            self.assertIn('id="board-search"', body)
            self.assertIn("需要你处理", body)

            # 每次请求重新读取数据库：新增工作项后无需重启服务即可看到。
            self.run_acc("work", "create", "--title", "第二个工作项", "--reviewer", "reviewer")
            _, _, body = get("/api/board")
            self.assertEqual(json.loads(body)["counts"]["work_items"], 2)
            _, _, scoped = get("/api/board?work=W-1")
            self.assertEqual([w["id"] for w in json.loads(scoped)["work_items"]], ["W-1"])

            with self.assertRaises(urllib.error.HTTPError) as cm:
                get("/api/board?work=W-99")
            self.assertEqual(cm.exception.code, 404)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                get("/nope")
            self.assertEqual(cm.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            if old_db is None:
                os.environ.pop("ACC_DB", None)
            else:
                os.environ["ACC_DB"] = old_db

    def test_board_serve_rejects_non_loopback_without_flag(self):
        out = self.run_acc("board", "serve", "--host", "0.0.0.0", "--port", "0", expect=1)
        self.assertIn("--allow-remote", out)


if __name__ == "__main__":
    unittest.main()