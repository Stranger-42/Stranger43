from unittest import TestCase
from unittest.mock import MagicMock

from notice_panel import notice_panel


class NoticePanelTests(TestCase):
    def test_no_guest_or_unbound_form(self):
        ui, sb = MagicMock(), MagicMock()
        notice_panel(ui, sb, None)
        sb.rpc.assert_not_called()
        sb.rpc.return_value.execute.return_value.data = "unavailable"
        notice_panel(ui, sb, "fixture")
        sb.rpc.assert_called_once_with("my_notice_status", {})
        ui.checkbox.assert_not_called()

    def test_fail_closed_without_exposing_exception(self):
        ui, sb = MagicMock(), MagicMock()
        sb.rpc.side_effect = RuntimeError("private")
        notice_panel(ui, sb, "fixture")
        ui.warning.assert_called_once()
        self.assertNotIn("private", str(ui.mock_calls))
        ui.checkbox.assert_not_called()

    def test_checkbox_alone_cannot_confirm(self):
        ui, sb = MagicMock(), MagicMock()
        sb.rpc.return_value.execute.return_value.data = "expired"
        ui.checkbox.return_value = True
        ui.form_submit_button.return_value = False
        notice_panel(ui, sb, "fixture")
        self.assertFalse(ui.checkbox.call_args.kwargs["value"])
        sb.rpc.assert_called_once_with("my_notice_status", {})
