"""The Monitor's metrics grid and Model card must keep their layout (W1174 -> W1452).

History: upstream PR #4968 put a block of text in the same auto-fit gauge grid, so the 9th card
wrapped alone onto an empty second row.  W1174 patched that layout (full-width Model strip).
Upstream v0.2.44 redesigned the dashboard into a twelve-column grid: Speed spans 7, Model spans 5
(one first row), the other gauges span 3 each.  This fork adopts the upstream redesign and the
W1174 override is retired; this test now pins the v0.2.44 declarations.

No browser runs in this repo, so this checks the declarations rather than the pixels.
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CSS = open(os.path.join(HERE, "web", "app.css"), encoding="utf-8").read()
JS = open(os.path.join(HERE, "web", "app.js"), encoding="utf-8").read()


def block(selector):
    m = re.search(r"(?m)^" + re.escape(selector) + r" \{[^}]*\}", CSS)
    return m.group(0) if m else ""


class ModelCard(unittest.TestCase):
    def test_the_card_is_still_the_first_metric(self):
        """It is upstream's card; the layout must not become a quiet removal."""
        self.assertIn('{key: "model", label: "Model"', JS)
        self.assertLess(JS.index('{key: "model"'), JS.index('{key: "speed"'))

    def test_the_grid_is_twelve_columns(self):
        self.assertIn(".metrics { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 14px; }", CSS)
        self.assertIn(".metric-card { grid-column: span 3; min-width: 0; padding: 18px; }", CSS)

    def test_speed_and_model_share_the_first_row(self):
        """Speed 7 + Model 5 = 12: the model card can no longer wrap alone onto an empty row."""
        self.assertIn('[data-metric="speed"] { grid-column: span 7; order: -1; }', CSS)
        self.assertIn('[data-metric="model"] { grid-column: span 5; }', CSS)

    def test_the_name_wraps_instead_of_overflowing(self):
        b = block(".model-card__name")
        self.assertIn("overflow-wrap: anywhere", b)

    def test_the_five_averages_sit_on_the_card(self):
        b = block(".model-card__facts")
        self.assertIn("display: grid", b)
        self.assertIn("grid-template-columns: auto 1fr", b)
        self.assertIn("margin-top: auto", b)


class GaugeRow(unittest.TestCase):
    def test_the_charts_share_one_baseline(self):
        self.assertIn(".metric-card .st-metric__spark { margin-top: auto; height: 34px; }", CSS)
        self.assertIn(".metric-card .st-metric { height: 100%; gap: 8px; }", CSS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
