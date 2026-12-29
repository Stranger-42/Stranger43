"""Exercise the opt-in panel with a synthetic Streamlit session."""
from streamlit.testing.v1 import AppTest

app = AppTest.from_string("""
import streamlit as st
from types import SimpleNamespace
from notice_panel import notice_panel
class Client:
    def rpc(self, name, params):
        state = st.session_state
        if name == "request_notice_verification":
            assert params == {"p_confirmed":True}
            state.phase = "pending_verification"
        elif name == "withdraw_notice_opt_in":
            assert params == {"p_subject":"fixture"}
            state.phase = "inactive"
        else:
            assert name == "my_notice_status" and params == {}
        return SimpleNamespace(execute=lambda:SimpleNamespace(
            data=True if name=="withdraw_notice_opt_in" else state.phase))
st.session_state.setdefault("phase","inactive")
notice_panel(st, Client(), "fixture")
""").run()
assert not app.exception and not app.checkbox[0].value
app.button[0].click().run()
assert app.warning and app.session_state.phase=="inactive"
app.checkbox[0].check()
app.button[0].click().run()
assert not app.exception and app.info and not app.checkbox and not app.text_input
app.button[0].click().run()
assert app.session_state.phase=="inactive" and not app.checkbox[0].value
for phase in ("pending_review","active_simulation"):
    app.session_state.phase = phase
    app.run()
    assert not app.exception and not app.checkbox and "سحب" in app.button[0].label
    app.button[0].click().run()
    assert app.session_state.phase=="inactive"
print("PASS: explicit request, pending, private restored status and self withdrawal")
