# Launcher args rows: positional fields and required validation
"""
			LAUNCHER ARGS ROW TESTS
			=======================
Issue #110: a dry/positional argument (no flag) is textfield-only - it must
never get a checkbox, and every positional must keep its field. Issue #109: a
required value that is still empty is marked, and Run/ENTER refuses to execute
until it is filled, naming what is missing.

These call the launcher's row builders directly; no terminal is opened.
"""

import argparse
import unittest

import tui

import utils.argspec as argspec
from program import views_tui


def _cap():
    return tui.detect()


def _item(rows):
    return {"kind": "script", "id": "demo", "label": "demo",
            "description": "", "usage": [], "args": rows}


def _panel(rows):
    state = {"items": [_item(rows)], "focus": 0, "right_width": 70}
    return state, views_tui._args_panel(state, 70, _cap())


class PositionalRowsTest(unittest.TestCase):
    """#110: positionals are field-only rows."""

    def test_dry_args_keep_a_field_and_no_checkbox(self):
        rows = views_tui._arguments(
            ["python exif_cloner.py <source_path> <target_path>"])
        self.assertEqual(len(rows), 2)
        state, panel = _panel(rows)
        self.assertEqual([row["name"] for row in panel["rows"]],
                         ["source_path", "target_path"])
        for row in panel["rows"]:
            self.assertIsNone(row["check"], "a positional got a checkbox")
            self.assertIsNotNone(row["field"], "a positional lost its field")
        panel["rows"][0]["field"].value = "in.jpg"
        panel["rows"][1]["field"].value = "out.jpg"
        self.assertEqual(views_tui._args_argv(panel), ["in.jpg", "out.jpg"])


class RequiredRowsTest(unittest.TestCase):
    """#109: required value args are marked and block the run."""

    def _rows(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("source")
        parser.add_argument("-o", "--out", required=True)
        parser.add_argument("--flag", action="store_true")
        return argspec.rows_from_spec(argspec.serialize(parser))

    def test_required_missing_is_marked_and_blocks_run(self):
        state, panel = _panel(self._rows())
        rows = {row["name"]: row for row in panel["rows"]}
        out, source = rows["-o/--out"], rows["source"]
        self.assertTrue(views_tui._required_mark(out))
        self.assertTrue(views_tui._required_mark(source))
        self.assertFalse(views_tui._required_mark(rows["--flag"]))
        panel["focus"] = len(panel["rows"])
        self.assertIsNone(views_tui._args_key(state, "enter"))
        self.assertIn("source", panel["error"])
        self.assertIn("-o/--out", panel["error"])
        source["field"].value = "in.jpg"
        out["check"].value = True
        out["field"].value = "out.jpg"
        result = views_tui._args_key(state, "enter")
        self.assertEqual(result,
                         ("run", "script", "demo",
                          ["-o", "out.jpg", "in.jpg"]))

    def test_all_optional_scripts_are_unmarked_and_run(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("-n", "--name")
        state, panel = _panel(
            argspec.rows_from_spec(argspec.serialize(parser)))
        self.assertFalse(views_tui._required_mark(panel["rows"][0]))
        panel["focus"] = len(panel["rows"])
        self.assertEqual(views_tui._args_key(state, "enter"),
                         ("run", "script", "demo", []))


if __name__ == "__main__":
    unittest.main()
