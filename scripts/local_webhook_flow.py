"""Signed WSGI requests into the disposable Supabase stack only."""
from io import BytesIO
import hmac
import json
import secrets
from urllib.parse import urlencode
from uuid import uuid4

from staging_smoke import require
from whatsapp_meta_test import MetaTestConnector, CALLBACK, HOST, PATH
from whatsapp_store import create_store_batch, RPC_PATH

SCOPE = ("123456", "987654")


def exercise_webhook(anon, server, sessions, item):
    require(server.url == "http://127.0.0.1:54321", "Local stack required")
    key, token = secrets.token_hex(32), secrets.token_hex(32)
    settings = dict(META_MODE="isolated-fixture", META_WEBHOOK_URL=CALLBACK,
                    META_GRAPH_VERSION="v1.0", META_WHATSAPP_ACCOUNT_ID=SCOPE[0],
                    META_WHATSAPP_PHONE_ID=SCOPE[1])
    prefix = "wamid." + uuid4().hex
    media = str(uuid4().int)
    messages = [{"type":kind, "id":prefix+kind, "from":item["sender_id"],
                 "timestamp":str(item["timestamp"]), kind:content}
                for kind, content in (("text", {"body":"شقة للبيع في الكرامة، ملاحظة خاصة"}),
                                      ("image", {"id":media,"caption":"١٠٠ م²، وصف صورة خاص"}),
                                      ("audio", {"id":str(uuid4().int)}))]

    def encode(account=SCOPE[0], phone=SCOPE[1], rows=messages):
        value = {"messaging_product":"whatsapp","metadata":{"phone_number_id":phone},"messages":rows}
        entry = {"id":account,"changes":[{"field":"messages","value":value}]}
        return json.dumps({"object":"whatsapp_business_account","entry":[entry]},ensure_ascii=False).encode()

    query = {"select":"id,source_kind,property_id,processing_status","wa_message_id":"like."+prefix+"*"}
    manager = sessions["active"]

    def stored():
        status, rows = manager.rest("GET","whatsapp_messages",query)
        require(status == 200, "Inbox read failed")
        return rows

    events = []
    def factory(short=False):
        def rpc(args):
            status, count = server.call("POST",RPC_PATH,args)
            events.append(status)
            if status != 200:
                raise RuntimeError("Private storage failure")
            return count-1 if short else count
        return MetaTestConnector(settings, app_secret=key, verify_token=token,
                                 store_batch=create_store_batch(rpc))

    def invoke(app, raw=b"", **overrides):
        env = {"wsgi.url_scheme":"https","HTTP_HOST":HOST,"PATH_INFO":PATH,
               "REQUEST_METHOD":"POST" if raw else "GET","CONTENT_TYPE":"application/json",
               "CONTENT_LENGTH":str(len(raw)), "wsgi.input":BytesIO(raw),
               "HTTP_X_HUB_SIGNATURE_256":"sha256="+hmac.digest(key.encode(),raw,"sha256").hex(),
               **overrides}
        replies = []
        def start(status, headers):
            if raw and status.startswith("200"):
                require(events[-1:] == [200] and len(stored()) == 3, "Premature webhook success")
            replies.append(int(status[:3]))
        body = b"".join(app(env, start))
        return replies[0], body

    app = factory()
    challenge = urlencode({"hub.mode":"subscribe","hub.verify_token":token,"hub.challenge":"31"})
    require(invoke(app, QUERY_STRING=challenge)==(200,b"31"),"Challenge failed")
    raw = encode()
    for invalid in ({"HTTP_HOST":"wrong.invalid"}, {"HTTP_X_HUB_SIGNATURE_256":"bad"},
                    {"CONTENT_TYPE":"text/plain"}, {"HTTP_FORWARDED":"proto=https"},
                    {"wsgi.url_scheme":"http","HTTP_X_FORWARDED_PROTO":"https"}):
        require(invoke(app,raw,**invalid)[0]==403,"Untrusted ingress accepted")
    for bad in (encode(account="1"),encode(phone="2")):
        require(invoke(app,bad)[0]==403,"Source mismatch accepted")
    require(not events and not stored(),"Rejected input reached storage")
    require(invoke(factory(short=True),raw)==(503,b"Retry later") and events==[200],
            "Short acknowledgement accepted")
    first = stored()
    ids = {row["source_kind"]:row["id"] for row in first}
    require(len(first)==len(ids)==3, "Missing durable rows after lost acknowledgement")
    for instance in (app, app, factory()):
        events.clear()
        require(invoke(instance,raw)==(200,b"OK") and events==[200],"Replay failure")
    conflict = [dict(messages[0],id=prefix+"extra"),dict(messages[0],text={"body":"changed"})]
    require(invoke(app,encode(rows=conflict))==(503,b"Retry later") and events[-1]==409,
            "Conflicting batch not redacted")
    final = stored()
    require(len(final)==3 and all(ids[r["source_kind"]]==r["id"] and r["property_id"] is None
            and r["processing_status"]=="received" for r in final),"Duplicate or published input")
    for api in (anon,sessions["ordinary"],sessions["inactive"]):
        code, rows = api.rest("GET","whatsapp_messages",query)
        require(code in (401,403) or (code==200 and not rows),"Webhook rows leaked")
    require(anon.rest("GET","published_properties",{"select":"id"})==(200,[]),"Unexpected listing")
    print("PASS: signed HTTPS WSGI to durable RPC, rejected ingress, short ack, 409 rollback, restart and privacy",flush=True)
    return ids, media
