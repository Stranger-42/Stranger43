import ast
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock

from whatsapp_review import preview, review_widget

APP = Path(__file__).resolve().parents[1] / "App.py"


def row(mid="one", text="أرض للبيع في الكرامة", **changes):
    return dict({"id": mid, "source_account_id": "123", "source_phone_number_id": "456",
                 "sender_phone": "0791234567", "processing_status": "received",
                 "source_kind": "text", "message_text": text}, **changes)


def check(*rows):
    return preview(rows, manager=True, confirmed=True)


class ReviewTests(TestCase):
    def test_role_and_confirmation(self):
        for manager, confirmed in ((False, True), (True, False), (None, True)):
            with self.assertRaises(PermissionError):
                preview([row()], manager=manager, confirmed=confirmed)
        ui = MagicMock()
        review_widget(ui, [row()], manager=False, load=MagicMock())
        self.assertFalse(ui.mock_calls)

    def test_reject_mixed_or_resolved(self):
        for change in (dict(source_account_id="1"), dict(source_phone_number_id="2"),
                       dict(sender_phone="3"), dict(sender_phone=""), dict(property_id="published"),
                       dict(processing_status="processed"), dict(processing_status="rejected")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check(row(), row("two", **change))
        with self.assertRaises(ValueError):
            check(row(), row())

    def test_manual_subset_has_no_public_side_effects(self):
        rows = [row(text="أرض للبيع في الكرامة، المالك فلان"),
                row("two", "السعر ٤٥٠٠٠ دينار أردني", source_kind="image"),
                row("three", "شقة للإيجار"), row("four", property_id="approved")]
        original = deepcopy(rows)
        ui = MagicMock()
        ui.multiselect.return_value = ["one", "two"]
        ui.checkbox.return_value = False
        review_widget(ui, rows, manager=True, load=lambda ids: [])
        ui.text.assert_not_called()
        ui.checkbox.return_value = True
        review_widget(ui, rows, manager=True, load=lambda ids: [])
        shown = str(ui.text.call_args_list)
        self.assertIn("45000", shown)
        self.assertIn("أرض", shown)
        for private in ("فلان", "0791234567", "شقة", "أرض للبيع في الكرامة"):
            self.assertNotIn(private, shown)
        self.assertNotIn("four", ui.multiselect.call_args.args[1])
        self.assertEqual(rows, original)

    def test_only_explicit_sale_total(self):
        for line in ("500 JOD شهريا", "500 دينار", "500 دينار كويتي", "500 USD",
                     "500 JOD /m²", "500 JOD للمتر", "500 JOD أسبوعياً", "500 JOD XYZ",
                     "500 JOD، 600 دولار", "500 JOD، 600 وحدة", "500 JOD، ليست للبيع", "500 JOD، إيجار"):
            with self.subTest(line=line):
                self.assertIsNone(check(row(), row("two", line))[0].price_jod)
        self.assertIsNone(check(row(text="500 JOD"))[0].price_jod)
        self.assertEqual(check(row(text="للبيع، 500 JOD"))[0].price_jod, 500)

    def test_rent_and_conflict(self):
        item, operation, unit = check(row(text="للإيجار، 500 JOD شهرياً"))
        self.assertEqual((item.price_jod, operation, unit), (None, "إيجار", "شهري"))
        self.assertEqual(check(row(), row("two", "إيجار"))[1], "متعارضة")
        self.assertIn("price_jod", check(row(), row("two", "500 JOD، 600 JOD"))[0].conflicts)

    def test_villa_not_reclassified(self):
        for line in ("فيلا على أرض", "فيلا مع شقة", "فلل وأرض"):
            result = check(row(text=line))[0]
            self.assertIsNone(result.property_type)
            self.assertTrue("property_type" in result.ambiguous or "property_type" in result.conflicts)

    def test_villa_sale_rent_and_conflicting_sources(self):
        for name in ("فيلا", "الفيلا", "فيللا", "ڤيلا", "فلة", "Villa"):
            item, op, _ = check(row(text=name + " للبيع في الكرامة، 180000 JOD"))
            self.assertEqual((item.property_type, op, item.price_jod), ("villa", "بيع", 180000))
        self.assertIsNone(check(row(text="فيلا ليست للبيع، 180000 JOD"))[0].price_jod)
        item, op, _ = check(row(text="فيلا للإيجار، 700 JOD"))
        self.assertEqual((item.property_type, op, item.price_jod), ("villa", "إيجار", None))
        self.assertIn("property_type", check(row(), row("two", "فيلا"))[0].conflicts)

    def test_panel_denies_before_read_and_retains_only_authorized_rpcs(self):
        panel = next(n for n in ast.parse(APP.read_text()).body
                     if isinstance(n, ast.FunctionDef) and n.name == "whatsapp_review_panel")
        env = {"is_admin": lambda sb: False}
        exec(compile(ast.Module(body=[panel], type_ignores=[]), "App.py", "exec"), env)
        client = MagicMock()
        env["whatsapp_review_panel"](client)
        self.assertFalse(client.mock_calls)
        calls = [n for n in ast.walk(panel) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "rpc"]
        self.assertCountEqual([n.args[0].value for n in calls], ["create_whatsapp_draft", "preview_wa_audio"])

    def test_audio_only_after_confirmation_and_no_raw_display(self):
        ui, load = MagicMock(), MagicMock(return_value=["42000 JOD، تفريغ خاص"])
        rows = [row(), row("audio", "", source_kind="audio")]
        ui.multiselect.return_value = ["one", "audio"]
        ui.checkbox.return_value = False
        review_widget(ui, rows, manager=True, load=load)
        load.assert_not_called()
        ui.checkbox.return_value = True
        review_widget(ui, rows, manager=True, load=load)
        load.assert_called_once_with(["one", "audio"])
        self.assertIn("42000", str(ui.text.call_args_list))
        self.assertNotIn("تفريغ خاص", str(ui.mock_calls))
        self.assertEqual(rows[1]["message_text"], "")

    def test_private_read_failure_never_falls_back_to_partial_preview(self):
        for response in ([], [""], [{"key": "private"}], None, ["one", "two"], RuntimeError("secret")):
            ui, load = MagicMock(), MagicMock()
            ui.multiselect.return_value = ["one", "two"]
            ui.checkbox.return_value = True
            load.side_effect = [response]
            review_widget(ui, [row(), row("two", "", source_kind="audio")], manager=True, load=load)
            ui.warning.assert_called_once()
            ui.text.assert_not_called()
            self.assertNotIn("secret", str(ui.mock_calls))
