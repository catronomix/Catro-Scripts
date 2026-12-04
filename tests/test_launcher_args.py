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


class EnterRunsAnywhereTest(unittest.TestCase):
    """#133: ENTER executes from a focused field or checkbox, not just Run."""

    def test_enter_runs_from_a_field_and_checkbox_and_validation_blocks(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("source")
        parser.add_argument("--out")
        state, panel = _panel(
            argspec.rows_from_spec(argspec.serialize(parser)))
        source = next(row for row in panel["rows"]
                      if row["name"] == "source")
        out = next(row for row in panel["rows"] if row["name"] == "--out")
        panel["focus"] = panel["rows"].index(source)
        self.assertIsNone(views_tui._args_key(state, "enter"))
        self.assertIn(source["name"], panel["error"] or "")

        # Filled in, ENTER from the checkbox row runs instead of toggling.
        source["field"].value = "in.jpg"
        out["check"].value = True
        out["field"].value = "out.bin"
        panel["focus"] = panel["rows"].index(out)
        self.assertEqual(views_tui._args_key(state, "enter"),
                         ("run", "script", "demo",
                          ["--out", "out.bin", "in.jpg"]))

        # SPACE keeps toggling the focused checkbox and never runs.
        self.assertIsNone(views_tui._args_key(state, "space"))
        self.assertFalse(out["check"].value)


class AlignedFieldsTest(unittest.TestCase):
    """#121: every value field starts on the same column, at 80 cols and up."""

    def _rows(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("-o", "--out", required=True)
        parser.add_argument("--a-rather-long-flag")
        parser.add_argument("source")
        return argspec.rows_from_spec(argspec.serialize(parser))

    def test_every_value_field_shares_one_start_column(self):
        for width in (80, 100, 132):
            with self.subTest(width=width):
                state, panel = _panel(self._rows())
                state["right_width"] = width
                fields = {id(row["field"]) for row in panel["rows"]
                          if row["field"] is not None}
                body = views_tui._args_rows_body(state, width, _cap())
                columns = [entry[1] for row in body
                           for entry in row.get("widgets", [])
                           if id(entry[0]) in fields]
                self.assertEqual(len(columns), 3, columns)
                self.assertEqual(len(set(columns)), 1, columns)
                widths = {row["field"].width for row in panel["rows"]
                          if row["field"] is not None}
                self.assertEqual(len(widths), 1, widths)

    def test_the_field_takes_the_room_left_by_the_label_column(self):
        state, panel = _panel(self._rows())
        field = next(row["field"] for row in panel["rows"]
                     if row["field"] is not None)
        label = max(len(row["name"]) for row in panel["rows"]) + 2
        # The panel keeps 6 columns for its own padding and the row prefix.
        self.assertEqual(field.width, max(8, (70 - 6) - (2 + 4 + label + 1)))


class NarrowWidthTest(unittest.TestCase):
    """#121 nit: a narrow pane shrinks the field instead of overpainting."""

    def test_the_field_stays_inside_a_60_column_pane(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--abcdefghijklmnopqrst")
        rows = argspec.rows_from_spec(argspec.serialize(parser))
        width = 60 - 60 // 3 - 1  # the 39-column right pane
        state = {"items": [_item(rows)], "focus": 0, "right_width": width}
        panel = views_tui._args_panel(state, width, _cap())
        field = panel["rows"][0]["field"]
        start = 2 + 4 + panel["label_width"] + 1
        self.assertGreaterEqual(field.width, 1)
        self.assertLessEqual(start + field.width, width - 4,
                             "the field paints over the right frame border")


class RightPaneClickTest(unittest.TestCase):
    """#141: a right-pane click never indexes a stale or empty args row."""

    def test_a_click_while_editing_does_not_press_enter(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("source")
        state, panel = _panel(
            argspec.rows_from_spec(argspec.serialize(parser)))
        state["mode"] = "args"
        panel["rows"][0]["field"].begin()
        panel["editing"] = True
        row = {"line": "", "widgets": [], "control": None}
        self.assertIsNone(views_tui._right_widget(state, row, object(), 0, 0))
        self.assertEqual(panel["focus"], 0)
        self.assertTrue(panel["editing"])

    def test_the_run_button_runs_an_empty_arguments_pane(self):
        state, panel = _panel([])
        state["mode"] = "args"
        panel["editing"] = True
        row = {"line": "", "widgets": [(panel["run"], 2)], "control": None}
        self.assertEqual(views_tui._right_widget(state, row, panel["run"], 0, 0),
                         ("run", "script", "demo", []))


class PlainInfoTest(unittest.TestCase):
    """#120: the browse pane lists args plainly, with no check widgets."""

    def test_the_info_list_has_no_checkbox(self):
        item = _item(["source_path", "--out"])
        item["usage"] = ["demo <source_path> --out OUT"]
        text = tui.strip_ansi("\n".join(
            views_tui._browse_rows(item, 70, _cap())))
        self.assertIn("ARGUMENTS", text)
        self.assertIn("source_path", text)
        self.assertNotIn("[ ]", text)
        self.assertNotIn("[x]", text)


if __name__ == "__main__":
    unittest.main()
