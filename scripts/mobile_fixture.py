"""Local Streamlit fixture. No backend initialization or real accounts."""
from pathlib import Path
import sys
from unittest.mock import MagicMock
import streamlit as st

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
source = (root / "App.py").read_text()
assert source.count("\nsb=client_for_session()") == 1
source = source.replace("from supabase import Client, create_client", "Client = object")
exec(source.split("\nsb=client_for_session()")[0])
secret = lambda *args: None
is_admin = lambda sb: True
items = [dict(id=str(uuid.UUID(int=i)), listing_number=i, property_type=k,
              transaction_type="rent" if i == 2 else "sale", title=t,
              price_jod=v, neighborhood="الشاطئ", area_sqm=120 if i==1 else 90 if i==2 else None, published_at="fixture",
              status="approved", description="تفاصيل تجريبية للعقار")
         for i, (k,t,v) in enumerate([("villa","فيلا مطلة على البحر",185000),
                                       ("apartment","شقة مفروشة",450),
                                       ("land","أرض سكنية",1200000)],1)]
messages = [dict(id=str(uuid.UUID(int=i << 96)), source_account_id="fake",
                 source_phone_number_id="fixture", sender_phone="اختبار",
                 processing_status="received", source_kind="text", message_text=t)
            for i,t in enumerate(["فيلا للبيع", "المساحة 120 م²"],1)]
st.session_state.setdefault("phase", "pending")
pending = dict(items[0],submission_source="whatsapp",owner_contact_name="تجريبي",owner_contact_phone="—",status=st.session_state.phase,updated_at="fixture")
sb = MagicMock()


def table(name):
    q = MagicMock()
    q.select.return_value = q.order.return_value = q.limit.return_value = q
    q.range.return_value = q.gte.return_value = q.eq.return_value = q.lte.return_value = q.not_.is_.return_value = q
    visible = [x for x in items if x["id"] == st.query_params.get("listing", x["id"])]
    q.execute.return_value.data = {"properties":[pending], "published_properties":visible,
                                   "whatsapp_messages":messages}.get(name, [])
    def update(values):
        assert values["status"] == "pending"
        if "valuation" in st.session_state:
            st.session_state.valuation["snapshot"]=None
        st.session_state.phase = "pending"
        return q
    q.update.side_effect = update
    return q


def rpc(name, body):
    if name == "review_valuation":
        val = st.session_state.setdefault("valuation",dict(amount=None,notes=None,snapshot=None,version=0))
        response = MagicMock()
        if "p_action" in body:
            assert body["p_version"] == val["version"]
            val["version"] += 1
            if body["p_action"]=="save":
                val.update(amount=body["p_amount"],notes=body["p_notes"],snapshot=None)
            else:
                val["snapshot"]=val["amount"] if body["p_action"]=="show" else None
            response.execute.return_value.data = True
        else:
            response.execute.return_value.data = val
        return response
    if name in ("list_wa_review_images","select_wa_review_image","cancel_wa_review_image"):
        assert body["p_listing"]==pending["id"] and body["p_expected"]=="fixture"
        response = MagicMock()
        mid = str(uuid.UUID(int=123456789 << 96))
        if name == "cancel_wa_review_image":
            assert body["p_message"]==mid and st.session_state.picked
            st.session_state.picked = False
            response.execute.return_value.data = True
        elif name == "list_wa_review_images":
            response.execute.return_value.data = [dict(message_id=mid,requested=st.session_state.get("picked",False))]
        else:
            assert body["p_message"]==mid and body["p_confirm"] is True
            st.session_state.picked = True
            response.execute.return_value.data = True
        return response
    if name == "preview_wa_audio":
        assert len(body["p_messages"]) == 2 and body["p_confirmed"]
        response = MagicMock()
        response.execute.return_value.data = []
        return response
    assert name == "approve_reviewed_property" and body["p_expected"] == "fixture"
    st.session_state.phase = "approved"
    pending["status"] = "approved"
    result = MagicMock()
    result.execute.return_value.data = True
    return result


sb.table.side_effect = table
sb.rpc.side_effect = rpc
exec(source.split("\nsb=client_for_session()")[1].split("if not sb:")[0])
if st.query_params.get("manager"):
    admin_page(sb)
else:
    public_page(sb)
