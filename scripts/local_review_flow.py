"""Isolated PostgREST assertions for the reviewed inbox and publication jobs."""
from concurrent.futures import ThreadPoolExecutor
import uuid
from staging_smoke import API, require


def exercise_review(anon, server, sessions, message_id):
    manager=sessions["active"]
    payload={
        "p_messages":[message_id],"p_group_confirmed":True,"p_consent_kind":"written","p_title":"Reviewed apartment only",
        "p_property_type":"apartment","p_transaction_type":"sale",
        "p_neighborhood":"العقبة","p_price_jod":42000,"p_owner_name":"Synthetic owner",
        "p_owner_phone":"0000000001","p_permission_confirmed":True,
        "p_description":"Reviewed public details","p_area_sqm":100,
        "p_address_private":"Synthetic private address",
    }
    def create(api, body):
        return api.call("POST","/rest/v1/rpc/create_whatsapp_draft",body)
    for api in (anon,server,sessions["ordinary"],sessions["inactive"]):
        status,_=create(api,payload)
        require(status in (401,403,404),f"Unauthorized draft RPC result {status}")
    status,_=create(manager,{**payload,"p_permission_confirmed":False})
    require(status==400,f"Missing owner permission result {status}")
    status,_=create(manager,{**payload,"p_price_jod":-1})
    require(status==400,f"Invalid price result {status}")

    def create_retry(_):
        return create(API(manager.url,manager.key,manager.token),payload)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(create_retry,range(2)))
    require(all(s==200 and isinstance(v,str) for s,v in results) and results[0][1]==results[1][1],
            f"Concurrent conversion failed (statuses {[s for s,_ in results]})")
    pid=str(uuid.UUID(results[0][1]))
    def get(api,table,select="*",key="id"):
        status,rows=api.rest("GET",table,{"select":select,key:"eq."+pid})
        require(status==200,f"Listing or job read failed: {table} ({status})")
        return rows
    def set_status(state):
        return manager.rest("PATCH","properties",{"id":"eq."+pid},{"status":state},prefer="return=minimal")[0]
    def jobs():
        return get(manager,"publication_jobs","channel,state,approval_generation","property_id")
    def require_states(expected,generation):
        rows=jobs()
        require(len(rows)==4 and {r["channel"]:r["state"] for r in rows}==expected
            and all(r["approval_generation"]==generation for r in rows),"Incorrect queue state or duplicate jobs")
    rows=get(manager,"properties","status,submission_source,owner_contact_phone,description")
    require(rows==[{"status":"pending","submission_source":"whatsapp","owner_contact_phone":"0000000001",
                    "description":"Reviewed public details"}],"Wrong reviewed draft or public text copied")
    status,linked=manager.rest("GET","whatsapp_messages",{"id":"eq."+message_id,"select":"property_id,processing_status,message_text"})
    require(status==200 and len(linked)==1 and linked[0]["property_id"]==pid and linked[0]["processing_status"]=="processed"
        and linked[0]["message_text"]=="Synthetic listing for test only","Inbox association or original text changed")
    require(get(anon,"published_properties")==[] and jobs()==[],"Pending draft visible or queued")
    print("PASS: authorized reviewed draft, consent, atomic concurrent conversion and private inbox",flush=True)
    # No role can manufacture publication jobs through the Data API, including managers.
    for api in (anon,sessions["ordinary"],sessions["inactive"],manager):
        status,_=api.rest("POST","publication_jobs",body={"property_id":pid,"channel":"website",
            "state":"published","approved_by":str(uuid.uuid4())},prefer="return=minimal")
        require(status in (401,403),f"Direct job write allowed ({status})")
    status,_=manager.rest("POST","properties",body={"title":"Bypass","property_type":"land",
        "transaction_type":"sale","region":"العقبة","price_jod":1,"status":"approved"},prefer="return=minimal")
    require(status in (400,403),"Manager could insert directly as approved")
    for api in (anon,sessions["ordinary"],sessions["inactive"]):
        status,_=api.rest("PATCH","properties",{"id":"eq."+pid},{"status":"approved"},prefer="return=minimal")
        require(status in (200,204,400,401,403),f"Unexpected approval attempt {status}")
    require(jobs()==[] and get(anon,"published_properties")==[],"Unauthorized approval generated jobs")
    require(set_status("approved") in (200,204),"Manager approval failed")
    expected={"website":"published","facebook":"manual_share","whatsapp_groups":"manual_share","whatsapp_customers":"blocked"}
    require_states(expected,1)
    public=get(anon,"published_properties")
    require(len(public)==1 and public[0]["status"]=="approved" and public[0]["description"]=="Reviewed public details"
        and not ({"owner_contact_phone","owner_contact_name","address_private","admin_notes"} & public[0].keys()),"Public data invalid")
    for api in (anon,sessions["ordinary"],sessions["inactive"]):
        status,rows=api.rest("GET","publication_jobs",{"property_id":"eq."+pid,"select":"*"})
        require(status in (401,403) or (status==200 and rows==[]),"Queue leaked to unprivileged role")
    status,_=manager.rest("PATCH","publication_jobs",{"property_id":"eq."+pid},{"state":"published"},prefer="return=minimal")
    require(status in (401,403),"Manager could directly falsify queue receipt")
    require(set_status("approved") in (200,204),"Safe repeated approval failed")
    require_states(expected,1)
    require(set_status("rejected") in (200,204),"Withdrawal failed")
    require_states({k:"cancelled" for k in expected},1)
    require(get(anon,"published_properties")==[],"Withdrawn property remained visible")
    require(set_status("approved") in (400,403),"Reapproval skipped pending state")
    require(set_status("pending") in (200,204) and set_status("approved") in (200,204),"Reapproval failed")
    require_states(expected,2)
    print("PASS: atomic manager approval, queue isolation, no external sends, replay and withdrawal",flush=True)
    status,_=manager.rest("DELETE","properties",{"id":"eq."+pid},prefer="return=minimal")
    require(status in (200,204) and jobs()==[],"Synthetic property cleanup failed")
    status,_=create(manager,payload)
    require(status==409,"Deleted prior draft could be recreated")
    print("PASS: duplicate tombstone after property removal",flush=True)
