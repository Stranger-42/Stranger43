"""Isolated PostgREST assertions for the reviewed inbox and publication jobs."""
from concurrent.futures import ThreadPoolExecutor
import uuid
from staging_smoke import API, require, approve, review_fixture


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
    version=get(manager,"properties","updated_at")[0]["updated_at"]
    for api in (anon,sessions["ordinary"],sessions["inactive"],server):
        require(approve(api,pid,version)[0] in (401,403,404),"Unauthorized review RPC")
    require(set_status("approved")==403,"Direct manager approval")
    require(manager.rest("PATCH","properties",{"id":"eq."+pid},{"admin_notes":"private"},
                         prefer="return=minimal")[0] in (200,204),"Private edit failed")
    require(approve(manager,pid,version)==(200,False) and not jobs(),"Stale field revision")
    version=get(manager,"properties","updated_at")[0]["updated_at"]
    def compete(_):
        return approve(API(manager.url,manager.key,manager.token),pid,version)
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(sorted(pool.map(compete,range(2)))==[(200,False),(200,True)],"Concurrent approval")
    print("PASS: revision RPC, active manager only, direct PATCH denied, stale field and concurrent approval")
    expected={"website":"published","facebook":"manual_share","whatsapp_groups":"manual_share","whatsapp_customers":"blocked"}
    require_states(expected,1)
    def filtered():
        code,rows=anon.rest("GET","published_properties",{
            "select":"id,title,price_jod,area_sqm","id":"eq."+pid,"published_at":"not.is.null",
            "property_type":"eq.apartment","transaction_type":"eq.sale","neighborhood":"eq.العقبة",
            "and":"(price_jod.gte.42000,price_jod.lte.42000,area_sqm.gte.100,area_sqm.lte.100)"})
        require(code==200,"Catalog filter failed")
        return rows
    require(filtered()==[dict(id=pid,title=payload["p_title"],price_jod=42000,area_sqm=100)],
            "Inclusive public search failed")
    public=get(anon,"published_properties")
    require(len(public)==1 and public[0]["status"]=="approved" and public[0]["description"]=="Reviewed public details"
        and not ({"owner_contact_phone","owner_contact_name","address_private","admin_notes"} & public[0].keys()),"Public data invalid")
    for api in (anon,sessions["ordinary"],sessions["inactive"]):
        status,rows=api.rest("GET","publication_jobs",{"property_id":"eq."+pid,"select":"*"})
        require(status in (401,403) or (status==200 and rows==[]),"Queue leaked to unprivileged role")
    status,_=manager.rest("PATCH","publication_jobs",{"property_id":"eq."+pid},{"state":"published"},prefer="return=minimal")
    require(status in (401,403),"Manager could directly falsify queue receipt")
    require(approve(manager,pid,version)==(200,False),"Approval replay")
    require_states(expected,1)
    request_id=str(uuid.uuid4())
    request_filter={"id":"eq."+request_id}
    buyer=dict(id=request_id,buyer_name="Private fixture",buyer_phone="0000000000",
               transaction_type="sale",property_type="apartment",neighborhood="العقبة",
               budget_min_jod=42000,budget_max_jod=42000,area_min_sqm=100,area_max_sqm=100)
    require(manager.rest("POST","buyer_requests",body=buyer,prefer="return=minimal")[0]==201,"Request fixture")
    def matches(api):
        return api.rest("POST","rpc/buyer_candidates",body={"p_request":request_id})
    def change_request(fields):
        return manager.rest("PATCH","buyer_requests",request_filter,fields,prefer="return=minimal")[0]
    for client in (anon,sessions["ordinary"],sessions["inactive"],server):
        require(matches(client)[0] in (401,403,404),"Unauthorized buyer matches")
    for key,value in (("transaction_type","rent"),("property_type","villa"),("neighborhood","البلد"),
                      ("budget_min_jod",None),("area_min_sqm",None)):
        patch={key:value}
        if key=="budget_min_jod": patch["budget_max_jod"]=41999
        if key=="area_min_sqm": patch["area_max_sqm"]=99
        require(change_request(patch)==204 and matches(manager)==(200,[]),"Incorrect buyer match")
        require(change_request({k:buyer[k] for k in patch})==204,"Restore buyer bounds")
    expected_row=dict(listing=pid,generation=1,number_label=str(get(manager,"properties","listing_number")[0]["listing_number"]),
                      title=payload["p_title"],price=42000,sqm=100)
    require(matches(manager)==(200,[expected_row]),"Inclusive match or private projection")
    require(change_request(dict(neighborhood=None,area_min_sqm=None,budget_max_jod=None))==204
            and matches(manager)==(200,[expected_row]),"Open bounds")
    choice=dict(status="matched",matched_listing=pid,matched_generation=1)
    require(change_request(dict(status="matched"))==409,"Unbound match")
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(sorted(pool.map(change_request,[choice,choice]))==[204,409],"Duplicate match")
    require(matches(manager)==(200,[]),"Repeated suggestion")
    require(set_status("rejected") in (200,204),"Withdrawal failed")
    require_states({k:"cancelled" for k in expected},1)
    require(get(anon,"published_properties")==[],"Withdrawn property remained visible")
    require(filtered()==[], "Withdrawn result in filtered catalog")
    print("PASS: inclusive public price and area filters, withdrawal refresh",flush=True)
    require(set_status("approved") in (400,403),"Reapproval skipped pending state")
    require(set_status("pending") in (200,204),"Withdrawal failed")
    require(approve(manager,pid,version)==(200,False),"Old generation reused")
    review_fixture(manager,pid)
    require_states(expected,2)
    require(matches(manager)==(200,[dict(expected_row,generation=2)]) and change_request(choice)==409,
            "Withdrawn match or old generation reused")
    require(change_request(dict(choice,matched_generation=2))==204,"New generation refused")
    require(change_request(dict(status="closed"))==204 and matches(manager)==(200,[]),"Closed request")
    print("PASS: buyer matching ACL, bounds, private projection, concurrent selection, withdrawal and generation",flush=True)
    public=get(anon,"published_properties")
    def decision(api, **kw):
        return api.rest("POST","rpc/review_valuation",body={"p_listing":pid,"p_expected":rev,**kw})
    def revision():
        return get(manager,"properties","updated_at")[0]["updated_at"]
    rev=revision()
    save=dict(p_action="save",p_version=0,p_amount=876543,p_notes="private-note-sentinel")
    for api in (anon,sessions["ordinary"],sessions["inactive"],server):
        for args in ({},save):
            require(decision(api,**args)[0] in (401,403,404),"Private valuation accessible")
    def race(_):
        return decision(API(manager.url,manager.key,manager.token),**save)[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(sorted(pool.map(race,range(2)))==[200,409],"Concurrent decision not fenced")
    require(get(anon,"published_properties")==public and revision()==rev,"Private save changed publication")
    require(decision(manager,p_action="show",p_version=1)[0]==400,"Approved disclosure allowed")
    require(set_status("pending") in (200,204),"Withdraw failed")
    require_states({k:"cancelled" for k in expected},2)
    rev=revision()
    require(decision(manager)[1]["notes"]==save["p_notes"],"Missing private notes")
    require(decision(manager,p_action="show",p_version=1)==(200,True),"Snapshot failed")
    require(approve(manager,pid,rev)==(200,False) and not get(anon,"published_properties"),"Stale disclosure")
    review_fixture(manager,pid)
    require_states(expected,3)
    rev=revision()
    require(decision(manager,**{**save,"p_version":2,"p_amount":987654})==(200,True),"Private edit failed")
    # The public read policy targets anon only. Authenticated non-managers see no row.
    for api in (sessions["ordinary"],sessions["inactive"]):
        require(get(api,"published_properties")==[], "Authenticated non-manager saw a listing")
    row=get(anon,"published_properties")[0]
    require(row["disclosed_value_jod"]==876543 and "987654" not in str(row)
            and save["p_notes"] not in str(row),"Snapshot leak")
    require(set_status("pending") in (200,204),"Second withdrawal failed")
    rev=revision()
    require(decision(manager)[1]["snapshot"] is None,"Disclosure retained")
    review_fixture(manager,pid)
    require_states(expected,4)
    require(get(anon,"published_properties")[0]["disclosed_value_jod"] is None,"Implicit disclosure")
    print("PASS: private valuation ACL, concurrent edit, frozen disclosure, withdrawal and hidden reapproval",flush=True)
    print("PASS: atomic manager approval, queue isolation, no external sends, replay and withdrawal",flush=True)
    status,_=manager.rest("DELETE","properties",{"id":"eq."+pid},prefer="return=minimal")
    require(status in (200,204) and jobs()==[],"Synthetic property cleanup failed")
    status,_=create(manager,payload)
    require(status==409,"Deleted prior draft could be recreated")
    print("PASS: duplicate tombstone after property removal",flush=True)


def exercise_freeze(anon, manager, pid, path, sessions):
    """Only called on an isolated synthetic property with one attached PNG."""
    from staging_smoke import BUCKET, PNG
    prop = {"id": "eq." + pid}
    images = {"property_id": "eq." + pid}
    endpoint = f"/storage/v1/object/{BUCKET}/{path}"

    def read(api, table, filters):
        code, rows = api.rest("GET", table, {**filters, "select":"*"})
        require(code == 200, f"Freeze query failed {table} ({code})")
        return rows

    def change(fields):
        return manager.rest("PATCH", "properties", prop, fields, prefer="return=minimal")[0]

    def generation(n, cancelled):
        jobs = read(manager, "publication_jobs", images)
        require(len(jobs) == 4 and all(j["approval_generation"] == n and
                (j["state"] == "cancelled") == cancelled for j in jobs), "Stale generation")

    public = read(anon, "published_properties", prop)
    photos = read(anon, "published_property_images", images)
    require(len(photos) == 1, "Expected approved image")
    for patch in ({"price_jod": 999}, {"description":"unreviewed"}, {"title":"changed"},
                  {"neighborhood":"changed"}, {"area_sqm":111}, {"status":"pending","bedrooms":3}):
        require(change(patch) == 400, "Approved field changed")
    require(change({"admin_notes":"private-note","address_private":"new private address"}) in (200,204),
            "Authorized private edits blocked")
    for api in (anon, sessions["ordinary"], sessions["inactive"], manager):
        if api is not manager:
            api.rest("PATCH", "properties", prop, {"price_jod":7, "status":"pending"}, prefer="return=minimal")
        api.rest("PATCH", "property_images", images, {"alt_text":"new"}, prefer="return=minimal")
        api.rest("DELETE", "property_images", images, prefer="return=minimal")
        api.rest("POST", "property_images", body={"property_id":pid, "bucket_id":BUCKET,
            "object_path":f"incoming/{pid}/{uuid.uuid4().hex}.png"}, prefer="return=minimal")
        code, _ = api.call("PUT", endpoint, PNG+b"changed", binary=True)
        require(code >= 400, f"Approved object overwritten ({code})")
        api.call("DELETE", f"/storage/v1/object/{BUCKET}", {"prefixes":[path]})
        require(manager.call("GET", endpoint, raw_response=True) == (200, PNG), "Object changed or removed")
    require(public == read(anon,"published_properties",prop) and photos == read(anon,"published_property_images",images),
            "Approved content changed or private data leaked")
    generation(1, False)
    require(change({"status":"pending"}) in (200,204), "Withdrawal failed")
    generation(1, True)
    require(not read(anon,"published_properties",prop) and not read(anon,"published_property_images",images),
            "Withdrawn data remained visible")
    require(anon.call("POST", f"/storage/v1/object/sign/{BUCKET}/{path}", {"expiresIn":60})[0] >= 400,
            "Withdrawn object could be signed")
    require(change({"status":"approved","price_jod":12345}) == 400, "Combined edit/approval allowed")
    require(change({"price_jod":12345,"description":"Revised"}) in (200,204), "Pending edit failed")
    version = read(manager,"properties",prop)[0]["updated_at"]
    code, _ = manager.rest("PATCH","property_images",images,{"alt_text":"Revised"},prefer="return=minimal")
    require(code in (200,204), "Pending image edit denied")
    require(approve(manager,pid,version)==(200,False), "Stale image review allowed")
    generation(1, True)
    # Both requests must contend on the parent. Only one can succeed for the same review version.
    version = read(manager,"properties",prop)[0]["updated_at"]
    def racing(edit):
        api = API(manager.url,manager.key,manager.token)
        if edit:
            return api.rest("PATCH","property_images",images,{"alt_text":"Race"},prefer="return=representation")
        return approve(api,pid,version)
    with ThreadPoolExecutor(max_workers=2) as pool:
        edit, approval = pool.map(racing, [True, False])
    require((edit[0] == 400 and approval[0] == 200 and approval[1])
            or (edit[0] == 200 and edit[1] and approval == (200, False)), "Image approval race")
    if not approval[1]:
        review_fixture(manager,pid)
    generation(2, False)
    require(read(anon,"published_properties",prop)[0]["price_jod"] == 12345, "Revised price missing")
    print("PASS: immutable approval, private edits, protected Storage, image race and new generation", flush=True)
