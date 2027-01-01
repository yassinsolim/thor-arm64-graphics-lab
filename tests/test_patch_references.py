# Copyright © Advanced Micro Devices, Inc., or its affiliates.
# SPDX-License-Identifier:  MIT

"""The patch notes stay honest: every committed patch is a well-formed
unified diff, and every patch the prose names by path exists on disk.

The markdown-link test only follows `](` links. The two docs above quote
the patches as ``mesa/….patch`` in prose, so they are checked here.
"""

import re
import unittest
from pathlib import Path

from tests.support import REPO

DOC_DIRS = ("docs", "mesa")
PATCH_DIRS = ("mesa", "diagnostics")


def prose_patch_references():
    """Patch filenames quoted as `mesa/….patch` or `diagnostics/….patch`."""
    found = set()
    for directory in DOC_DIRS:
        for doc in (REPO / directory).rglob("*.md"):
            text = doc.read_text(encoding="utf-8")
            found.update(re.findall(r"(?:mesa|diagnostics)/([a-zA-Z0-9._-]+\.patch)", text))
    return found


class PatchReferences(unittest.TestCase):
    def test_every_quoted_patch_path_exists(self):
        for name in sorted(prose_patch_references()):
            with self.subTest(patch=name):
                found = [
                    path
                    for directory in PATCH_DIRS
                    if (path := REPO / directory / name).is_file()
                ]
                self.assertTrue(found, f"docs quote {name} but it is not committed")

    def test_every_committed_patch_is_quoted_or_linked(self):
        committed = {
            path.name
            for directory in PATCH_DIRS
            for path in (REPO / directory).glob("*.patch")
        }
        quoted = prose_patch_references()
        linked = set()
        for directory in DOC_DIRS:
            for doc in (REPO / directory).rglob("*.md"):
                linked.update(
                    Path(target).name
                    for target in re.findall(
                        r"\]\(([^)#\s]+\.patch)", doc.read_text(encoding="utf-8")
                    )
                )
        unclaimed = committed - quoted - linked
        self.assertEqual(unclaimed, set(), "committed patches no prose mentions")


class PatchShape(unittest.TestCase):
    def test_unified_diff_headers_and_hunks(self):
        for directory in PATCH_DIRS:
            for path in (REPO / directory).glob("*.patch"):
                with self.subTest(path.name):
                    lines = path.read_text(encoding="utf-8").splitlines()
                    self.assertTrue(
                        any(line.startswith("@@") for line in lines),
                        "no @@ hunk header",
                    )
                    self.assertTrue(
                        any(line.startswith("--- ") for line in lines)
                        and any(line.startswith("+++ ") for line in lines),
                        "no ---/+++ file headers",
                    )


if __name__ == "__main__":
    unittest.main()
