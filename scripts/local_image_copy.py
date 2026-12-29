"""CI only. The disposable DB socket never becomes an app credential."""
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, build_opener, ProxyHandler
import json
import re
import subprocess
from uuid import UUID

from staging_smoke import require, review_fixture, approve
from staging_smoke import NoRedirect
from whatsapp_image import MAX_BYTES
from whatsapp_image_worker import ReviewImageWorker


def exercise_copy(anon, server, sessions, container, pid, mid, other, rev, original, read):
    require(container.startswith("supabase_db_aqaba-ci-") and server.url=="http://127.0.0.1:54321",
            "Isolated environment required")
    manager = sessions["active"]
    def choose(api, **overrides):
        args = dict(p_listing=pid,p_message=mid,p_expected=rev,p_confirm=True)
        return api.rest("POST","rpc/select_wa_review_image",body={**args,**overrides})

    def options(api, listing=pid):
        return api.rest("POST","rpc/list_wa_review_images",body=dict(p_listing=listing,p_expected=rev))

    for api in (anon,sessions["ordinary"],sessions["inactive"],server):
        require(options(api)[0] in (401,403,404),"Image options leaked")
        require(choose(api)[0] in (401,403,404),"Unauthorized image selection")
    require(choose(manager,p_confirm=False)[0]==403,"Missing image confirmation")
    require(choose(manager,p_message=other)==(200,False),"Unlinked image selected")
    require(choose(manager,p_expected="2000-01-01T00:00:00Z")== (200,False),"Stale choice")
    require(options(manager,other)==(200,[]) and choose(manager,p_listing=other)==(200,False),
            "Wrong listing accepted")
    ready = (200,[{"message_id":mid,"requested":False}])
    require(options(manager)==ready,"Eligibility or projection failed")

    def sql(statement):
        result = subprocess.run(["docker","exec","-i",container,"psql","-XAtq","-U","postgres",
                                 "-d","postgres","-v","ON_ERROR_STOP=1"],input=statement,
                                text=True,capture_output=True,timeout=15)
        require(result.returncode==0,"Isolated image worker transaction failed")
        return result.stdout.strip()

    # Only in this disposable stack, model a job that lost its complete status.
    for state in ("failed","pending"):
        sql(f"update private.wa_media_jobs set state='{state}' where original_id='{UUID(mid)}';")
        require(options(manager)==(200,[]) and choose(manager)==(200,False),"Unready image selectable")
    sql(f"update private.wa_media_jobs set state='complete' where original_id='{UUID(mid)}';")
    require(options(manager)==ready,"Eligible image missing")
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempt = pool.submit(choose,manager)
        edit = pool.submit(manager.rest,"PATCH","properties",{"id":"eq."+pid},
                           {"admin_notes":"synthetic edit"},prefer="return=representation")
        code, changed = edit.result()
        require(code==200 and len(changed)==1 and attempt.result()[0]==200,"Concurrent edit failed")
    require(options(manager)==(200,[]) and choose(manager)==(200,False),"Stale selection accepted")
    rev = changed[0]["updated_at"]
    require(options(manager)==ready and choose(manager)==(200,True) and choose(manager)==(200,False),
            "Fresh choice or duplicate guard failed")
    require(options(manager)==(200,[{"message_id":mid,"requested":True}]),"Request status missing")
    print("PASS: manager-only image options, incomplete/failed exclusion, concurrent revision and request status",
          flush=True)
    where = f"c.listing='{UUID(pid)}' and c.message='{UUID(mid)}'"
    def current():
        return str(UUID(sql(f"select request_id from private.wa_image_choices c where {where};")))

    def step(rid, action, lease=None, digest=None, obj=None):
        require(action in ("claim","prepare","inspect","finish","fail"),"Invalid action")
        require(digest is None or re.fullmatch("[0-9a-f]{64}",digest),"Invalid digest")
        def uid(value):
            return f"'{UUID(value)}'" if value else "null"
        fingerprint = f"'{digest}'" if digest else "null"
        return json.loads(sql(f"select private.image_step({uid(rid)},'{action}',"
                              f"{uid(lease)},{fingerprint},{uid(obj)});"))

    require(sql("""select bool_or(has_function_privilege(rolname,
      'private.image_step(uuid,text,uuid,text,uuid)','EXECUTE'))
      from pg_roles where rolname in ('anon','authenticated','service_role');""")=="f","Worker grant")
    def refresh():
        code, rows = manager.rest("GET","properties",{"id":"eq."+pid,"select":"updated_at"})
        require(code==200 and len(rows)==1,"Missing revision")
        return rows[0]["updated_at"]

    rid = current()
    old = step(rid,"claim")
    cancel = dict(p_listing=pid,p_message=mid,p_expected=rev)
    for api in (anon,sessions["ordinary"],sessions["inactive"],server):
        require(api.rest("POST","rpc/cancel_wa_review_image",body=cancel)[0] in (401,403,404),
                "Unauthorized cancel")
    require(manager.rest("POST","rpc/cancel_wa_review_image",body=cancel)==(200,True),"Cancel failed")
    require(step(rid,"prepare",old["lease"],"1"*64)["state"]=="cancelled","Cancelled request reused")
    rev = refresh()
    require(choose(manager)==(200,True),"Reselection failed")
    rid = current()
    old = step(rid,"claim")
    reviewer = UUID(sql(f"select reviewer from private.wa_image_choices c where {where};"))
    sql(f"update public.admin_users set active=false where user_id='{reviewer}';")
    require(step(rid,"prepare",old["lease"],"1"*64)["state"]=="cancelled","Inactive reviewer")
    sql(f"update public.admin_users set active=true where user_id='{reviewer}';")
    require(step(rid,"claim")["state"]=="cancelled" and choose(manager)==(200,True),"Revoked choice revived")

    bucket = "property-images"
    opener = build_opener(ProxyHandler({}),NoRedirect())
    def fetch(bucket_id,path):
        req = Request(server.url+"/storage/v1/object/"+bucket_id+"/"+path,
                      headers={"apikey":server.key,"Authorization":"Bearer "+server.token})
        with opener.open(req,timeout=15) as response:
            return response.read(MAX_BYTES+1), response.headers.get_content_type()

    counts = [0,0,0]
    def source(path):
        counts[0]+=1
        return fetch("wa-private-media",path)
    def saved(path):
        counts[2]+=1
        data, mime = fetch(bucket,path)
        require(data!=original and b"private-fixture" not in data,"Metadata retained")
        return data,mime
    def upload(path,data,mime):
        counts[1]+=1
        require(server.call("POST","/storage/v1/object/"+bucket+"/"+path,data,binary=True,
                            mime=mime)[0] in (200,201),"Create-only upload failed")

    # Interleave an edit between verified readback and transaction commit.
    rid = current()
    def edit_before_finish(*args):
        if args[1]=="finish":
            code,_ = manager.rest("PATCH","properties",{"id":"eq."+pid},{"admin_notes":"later edit"},
                                  prefer="return=minimal")
            require(code in (200,204),"Edit failed")
        return step(*args)
    require(ReviewImageWorker(edit_before_finish,source,saved,upload).run(rid)=="cancelled",
            "Stale image attached")
    orphan = sql(f"select output_path from private.wa_image_choices c where {where};")
    require(anon.call("POST","/storage/v1/object/sign/"+bucket+"/"+orphan,{"expiresIn":60})[0]>=400,
            "Unattached object exposed")
    rev = refresh()
    require(choose(manager)==(200,True) and step(rid,"claim")["state"]=="cancelled","Stale request")
    rid = current()
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _:step(rid,"claim"),range(2)))
    require(sorted(x["state"] for x in claims)==["busy","working"],"Double claim")
    old = next(x for x in claims if x["state"]=="working")
    path = old["path"]
    require(path!=orphan,"Stale path reused")
    sql(f"update private.wa_image_choices set deadline=now()-interval '1 second' where request_id='{UUID(rid)}';")
    fresh = step(rid,"claim")
    require(fresh["lease"]!=old["lease"] and step(rid,"prepare",old["lease"],"1"*64)["state"]=="stale",
            "Expired lease accepted")
    require(step(rid,"fail",fresh["lease"])["state"]=="retry","Lease release failed")
    print("PASS: image cancellation, revocation, concurrent edit, opaque orphan and lease fencing",flush=True)

    counts[:] = [0,0,0]
    def lost_upload(*args):
        upload(*args)
        raise TimeoutError
    require(ReviewImageWorker(step,source,saved,lost_upload).run(rid)=="retry" and counts==[1,1,0],
            "Lost third upload not staged")
    def attach(bucket_id,object_path):
        return manager.rest("POST","property_images",body=dict(property_id=pid,bucket_id=bucket_id,
                            object_path=object_path),prefer="return=minimal")[0]
    require(attach("wa-private-media",old["source"]) in (400,403),"Original attachment")
    require(attach(bucket,path)==403,"Attachment without verification")
    def lost_commit(*args):
        result = step(*args)
        if args[1] in ("finish","fail"):
            raise TimeoutError
        return result
    require(ReviewImageWorker(lost_commit,source,saved,upload).run(rid)=="unknown","ACK loss not staged")
    require(ReviewImageWorker(step,source,saved,upload).run(rid)=="complete" and counts==[1,1,1],
            "Recovery repeated transfer or missed commit")
    print("PASS: final image upload and commit ACK loss, restart, single render and attachment",flush=True)
    endpoint = "/storage/v1/object/"+bucket+"/"+path
    query = {"property_id":"eq."+pid,"select":"object_path"}
    sign = "/storage/v1/object/sign/"+bucket+"/"+path
    require(anon.rest("GET","published_property_images",query)==(200,[]),"Premature image row")
    require(anon.call("POST",sign,{"expiresIn":60})[0]>=400,"Premature image signing")
    require(anon.call("GET",endpoint,raw_response=True)[0]>=400,"Premature download")
    require(approve(manager,pid,rev)==(200,False),"Stale approval after attachment")
    review_fixture(manager,pid)
    require(anon.rest("GET","published_property_images",query)==(200,[{"object_path":path}]),
            "Wrong published image")
    require(anon.call("POST",sign,{"expiresIn":60})[0]==200,"Approved image signing")
    require(anon.call("POST","/storage/v1/object/sign/wa-private-media/"+old["source"],
                      {"expiresIn":60})[0]>=400 and read(old["source"])==original,"Original exposed or changed")
    print("PASS: explicit image selection, pixel-only copy, pending isolation, fresh approval, private original",flush=True)
