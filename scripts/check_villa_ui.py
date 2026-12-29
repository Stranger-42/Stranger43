"""Run from repository root with Streamlit installed, no live Supabase connection."""
import ast
from pathlib import Path
from streamlit.testing.v1 import AppTest

src = Path("App.py").read_text()
functions = {node.name: ast.get_source_segment(src, node) for node in ast.parse(src).body
             if isinstance(node, ast.FunctionDef)}
setup = """
import streamlit as st
import uuid
from unittest.mock import MagicMock
from aqaba_catalog import PT, AREAS
from listing_share import public_share_text
TT = {"بيع":"sale","إيجار":"rent"}
PT_AR = {v:k for k,v in PT.items()}
TT_AR = {v:k for k,v in TT.items()}
sb = MagicMock()
def secret(name): return None
IMG_TYPES = {"image/png"}
"""

def run(names, script):
    code = setup + "\n".join(functions[name] for name in names) + "\n" + script
    app = AppTest.from_string(code).run()
    assert not app.exception
    return app

app = run(["money", "public_page"], """
items=[dict(id=str(i),property_type=kind,transaction_type=op,title=title,price_jod=price,status="approved")
       for i,(kind,op,title,price) in enumerate([("villa","sale","فيلا بيع",180000),
       ("villa","rent","فيلا إيجار",750),("shop","rent","محل",400)])]
query=sb.table().select().order.return_value
query.eq.return_value=query
query.lte.return_value=query
query.limit().execute().data=items
query.execute().data=[]
sb.table().select().eq().order().limit(1).execute().data=[]
public_page(sb)
""")
app.selectbox[0].select("فيلا").run()
assert len(app.button)==2 and not app.exception
for operation in ("بيع", "إيجار"):
    app.selectbox[2].select(operation).run()
    assert not app.exception and len(app.button)==1 and app.button[0].label.startswith("فيلا "+operation)
    assert not any("/ شهر" in m.value for m in app.markdown)
    if operation=="بيع":
        app.number_input[0].set_value(1000).run()
        assert not app.button
    else:
        assert app.number_input[0].value==0

app = run(["submit_listing","listing_form"], """
listing_form(sb)
if sb.table().insert.called:
    data = sb.table().insert.call_args.args[0]
    assert (data["property_type"],data["transaction_type"],data["price_jod"])==("villa","rent",750)
    assert "status" not in data
""")
app.selectbox[0].select("فيلا")
app.selectbox[1].select("إيجار")
app.number_input[0].set_value(750)
for field in app.text_input:
    if "*" in field.label:
        field.set_value("0000000000" if "هاتف" in field.label else "بيانات اختبار")
app.checkbox[0].check()
app.button[0].click().run()
assert not app.exception and app.success
print("PASS: Streamlit villa submission, rental and sale filters, separate price caps")
