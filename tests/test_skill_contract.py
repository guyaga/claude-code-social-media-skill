from __future__ import annotations

import unittest
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).parents[1]
README = (REPOSITORY_ROOT / "README.md").read_text(encoding="utf-8")
SKILL = (REPOSITORY_ROOT / "SKILL.md").read_text(encoding="utf-8")


class SkillContractTests(unittest.TestCase):
    def test_credentials_stay_in_the_process_environment(self) -> None:
        forbidden_instructions = (
            "grep UPLOAD_POST_API_KEY",
            "~/.env",
            "or `.env` file",
            "common project `.env` locations",
        )
        for instruction in forbidden_instructions:
            with self.subTest(instruction=instruction):
                self.assertNotIn(instruction, SKILL)
        self.assertIn(
            "Never search, read, parse, print, or copy `.env` files.",
            SKILL,
        )

    def test_install_includes_the_checked_helper(self) -> None:
        self.assertIn(
            "cp scripts/xquik_context.py "
            "~/.claude/skills/social-media-post/scripts/xquik_context.py",
            README,
        )
        self.assertIn(
            "cp claude-code-social-media-skill/scripts/xquik_context.py",
            README,
        )

    def test_xquik_requires_separate_paid_read_approval(self) -> None:
        self.assertIn("approval for that one paid read", SKILL)
        self.assertIn("--approve-paid-read", SKILL)
        self.assertIn("Upload Post approval does not count", SKILL)


if __name__ == "__main__":
    unittest.main()
