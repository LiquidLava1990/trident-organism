"""Fast tier, directed part: one test per catalogue entry, every variant made by the organism's code during its wake.

The membrane entries need the real sandbox and live in test_org_harness_membrane.py.
"""

from __future__ import annotations

import unittest

from org_harness import CATALOGUE, HarnessCase, directed_plan, method_name, plan_test


class CatalogueTests(HarnessCase):
    """test_<group>_<entry>: org_harness.directed_plan(entry), then the four guarantees."""


for _index, _entry in enumerate(entry for entry in CATALOGUE if not entry.membrane):
    setattr(CatalogueTests, f"test_{method_name(_entry.group)}_{method_name(_entry.name)}", plan_test(directed_plan(_entry, 1000 + _index)))


if __name__ == "__main__":
    unittest.main()
