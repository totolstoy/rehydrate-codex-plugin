#!/usr/bin/env python3

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "rehydrate"
METADATA_RESERVE_BYTES = 3 * 1024


class CompactHookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        cls.hook = config["hooks"]["SessionStart"][0]["hooks"][0]
        cls.budget_bytes = cls.hook["additionalContextLimit"] * 4
        cls.skill = (PLUGIN / "skills" / "rehydrate" / "SKILL.md").read_text(encoding="utf-8")

    def run_hook(self, payload, plugin_root=PLUGIN):
        env = {**os.environ, "PLUGIN_ROOT": str(plugin_root)}
        command = self.hook["commandWindows"] if os.name == "nt" else self.hook["command"]
        command = command.replace("%PLUGIN_ROOT%", str(PLUGIN)).replace("${PLUGIN_ROOT}", str(PLUGIN))
        encoded = payload.encode("utf-8")
        result = subprocess.run(
            command, shell=True, input=encoded, capture_output=True, env=env,
            timeout=self.hook["timeout"],
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stderr, b"")
        self.assertLessEqual(len(result.stdout), self.budget_bytes)
        output = result.stdout.decode("utf-8").replace("\r\n", "\n")
        self.assertTrue(output.startswith("<rehydrate-trigger>\n"))
        self.assertTrue(output.endswith(payload + "\n</rehydrate-trigger>\n"))
        return output, len(result.stdout) - len(encoded)

    def test_automatic_activation_only_matches_compact(self):
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(list(hooks), ["SessionStart"])
        self.assertEqual(len(hooks["SessionStart"]), 1)
        matcher = re.compile(hooks["SessionStart"][0]["matcher"])
        for source in ("startup", "resume", "clear", "compact", "precompact", "compact-other"):
            self.assertEqual(bool(matcher.search(source)), source == "compact")

    def test_full_skill_reserves_metadata_space(self):
        output, instruction_bytes = self.run_hook("{}")
        self.assertIn(self.skill, output)
        self.assertIn("already loaded", output)
        self.assertIn("recall --session-id ID_OR_LINK", output)
        self.assertLessEqual(instruction_bytes, self.budget_bytes - METADATA_RESERVE_BYTES)

    def test_long_and_unicode_metadata_remain_complete(self):
        for directory in ("nested-workspace/" * 55, "\u5de5\u4f5c\u533a/" * 80, "C:\\" + "nested-workspace\\" * 50):
            with self.subTest(directory=directory[:30]):
                payload = json.dumps({
                    "source": "compact",
                    "session_id": "00000000-0000-0000-0000-000000000000",
                    "cwd": directory,
                    "transcript_path": directory + "sessions/2026/09/25/rollout-00000000-0000-0000-0000-000000000000.jsonl",
                    "model": "test-model",
                    "permission_mode": "default",
                }, ensure_ascii=False)
                self.assertLessEqual(len(payload.encode("utf-8")), METADATA_RESERVE_BYTES)
                output, _ = self.run_hook(payload)
                self.assertIn(self.skill, output)

    def test_metadata_reserve_boundary_remains_complete(self):
        metadata = {"source": "compact", "padding": ""}
        size = len(json.dumps(metadata).encode("utf-8"))
        metadata["padding"] = "x" * (METADATA_RESERVE_BYTES - size)
        output, _ = self.run_hook(json.dumps(metadata))
        self.assertIn(self.skill, output)

    def test_crlf_skill_reserves_metadata_space(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill = Path(temp_dir) / "skills" / "rehydrate" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_bytes(self.skill.replace("\n", "\r\n").encode("utf-8"))
            output, instruction_bytes = self.run_hook("{}", Path(temp_dir))
        self.assertIn(self.skill, output)
        self.assertLessEqual(instruction_bytes, self.budget_bytes - METADATA_RESERVE_BYTES)

    def test_missing_skill_uses_bounded_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output, instruction_bytes = self.run_hook("{}", Path(temp_dir))
        self.assertIn("<skill-load-fallback>", output)
        self.assertIn("recall --session-id ID_OR_LINK", output)
        self.assertNotIn("already loaded", output)
        self.assertLessEqual(instruction_bytes, self.budget_bytes - METADATA_RESERVE_BYTES)

    def test_whitespace_skill_uses_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill = Path(temp_dir) / "skills" / "rehydrate" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(" \t\n", encoding="utf-8")
            output, _ = self.run_hook("{}", Path(temp_dir))
        self.assertIn("<skill-load-fallback>", output)
        self.assertNotIn("<skill>", output)


if __name__ == "__main__":
    unittest.main()
