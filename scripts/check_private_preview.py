from pathlib import Path
from streamlit.testing.v1 import AppTest
src=Path('App.py').read_text()
panel=src[src.index("def whatsapp_review_panel"):src.index("def publication_panel")]
script="""
from unittest.mock import MagicMock
import streamlit as st
from whatsapp_review import review_widget
from aqaba_catalog import PT,AREAS
TT={'بيع':'sale','إيجار':'rent'}
sb=MagicMock()
def is_admin(sb): return True
rows=[dict(id=str(i),source_account_id='1',source_phone_number_id='2',sender_phone='3',source_kind='text',processing_status='received',message_text=t) for i,t in enumerate(['أرض للبيع في الكرامة',''])]
rows[1]['source_kind']='audio'
sb.rpc.return_value.execute.return_value.data=['45000 JOD']
sb.table().select().not_.is_().order().limit().execute().data=rows
""" + panel + """
whatsapp_review_panel(sb)
if sb.rpc.called:
    sb.rpc.assert_called_once_with("preview_wa_audio", {"p_messages": ["0","1"], "p_confirmed": True})
"""
at=AppTest.from_string(script).run()
assert not at.exception
at.multiselect[0].set_value(['0','1']).run()
at.checkbox[0].check().run()
assert not at.exception and any("45000" in t.value for t in at.text)
assert all(x.value is None for x in at.selectbox)
assert at.number_input[0].value is None
assert len(at.checkbox) == 2 and not at.checkbox[1].value
at.button[0].click().run()
assert not at.exception and at.warning
at.multiselect[0].set_value(['0']).run()
assert not at.exception and not at.checkbox[0].value and not at.button
print("PASS real Streamlit panel selection, private preview, empty fields, read-only audio RPC")
