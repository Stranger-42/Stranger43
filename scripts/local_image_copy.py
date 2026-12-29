"""CI only. The disposable DB socket never becomes an app credential."""
from hashlib import sha256
import json
import re
import subprocess
from uuid import UUID

from staging_smoke import require, review_fixture, approve
from whatsapp_image import review_copy, validate_image


def exercise_copy(anon, server, sessions, container, pid, mid, other, rev, original, read):
    require(container.startswith("supabase_db_aqaba-ci-") and server.url=="http://127.0.0.1:54321",
            "Isolated environment required")
    manager = sessions["active"]
    def choose(api, **overrides):
        args = dict(p_listing=pid,p_message=mid,p_expected=rev,p_confirm=True)
        return api.rest("POST","rpc/select_wa_review_image",body={**args,**overrides})

    for api in (anon,sessions["ordinary"],sessions["inactive"],server):
        require(choose(api)[0] in (401,403,404),"Unauthorized image selection")
    require(choose(manager,p_confirm=False)[0]==403,"Missing image confirmation")
    require(choose(manager,p_message=other)==(200,False),"Unlinked image selected")
    require(choose(manager,p_expected="2000-01-01T00:00:00Z")== (200,False),"Stale choice")
    require(choose(manager)==(200,True) and choose(manager)==(200,False),"Duplicate choice")

    def sql(statement):
        result = subprocess.run(["docker","exec","-i",container,"psql","-XAtq","-U","postgres",
                                 "-d","postgres","-v","ON_ERROR_STOP=1"],input=statement,
                                text=True,capture_output=True,timeout=15)
        require(result.returncode==0,"Isolated image worker transaction failed")
        return result.stdout.strip()

    where = f"c.listing='{UUID(pid)}' and c.message='{UUID(mid)}'"
    job = json.loads(sql(f"""select json_build_object('source',j.object_key,'mime',j.mime,
         'digest',j.digest,'path',c.output_path)
      from private.wa_image_choices c join private.wa_media_jobs j on j.id=c.job
      join public.properties p on p.id=c.listing and p.status='pending' and p.updated_at=c.revision
      join public.admin_users a on a.user_id=c.reviewer and a.active
      where {where} and j.state='complete' and c.verified_object is null;"""))
    path, mime = job["path"], job["mime"]
    ext = "png" if mime=="image/png" else "jpg"
    require(re.fullmatch(f"incoming/{UUID(pid)}/[a-f0-9]{{32}}[.]{ext}",path) and
            re.fullmatch("v1/[a-f0-9-]{36}/[a-f0-9]{64}",job["source"]), "Invalid image path")
    raw = read(job["source"])
    require(raw==original and sha256(raw).hexdigest()==job["digest"],"Invalid private source")
    copy = review_copy(raw,mime)
    require(copy!=raw and b"private-fixture" not in copy,"Metadata retained")
    bucket = "property-images"
    endpoint = "/storage/v1/object/"+bucket+"/"+path
    require(server.call("POST",endpoint,copy,binary=True,mime=mime)[0] in (200,201),"Copy upload")
    def attach(bucket_id,object_path):
        return manager.rest("POST","property_images",body=dict(property_id=pid,bucket_id=bucket_id,
                            object_path=object_path),prefer="return=minimal")[0]
    require(attach("wa-private-media",job["source"]) in (400,403),"Original attachment")
    require(attach(bucket,path)==403,"Attachment without verification")
    obj = UUID(sql(f"select id from storage.objects where bucket_id='{bucket}' and name='{path}';"))
    code,saved = server.call("GET",endpoint,raw_response=True)
    require(code==200 and saved==copy,"Copy changed")
    validate_image(saved,mime)
    sql(f"""begin;
      select 1 from public.properties where id='{UUID(pid)}' for update;
      update private.wa_image_choices c set verified_object='{obj}'
        where {where} and c.output_path='{path}' and c.verified_object is null;
      insert into public.property_images(property_id,bucket_id,object_path,is_cover)
        values('{UUID(pid)}','{bucket}','{path}',true);
      commit;""")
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
    require(anon.call("POST","/storage/v1/object/sign/wa-private-media/"+job["source"],
                      {"expiresIn":60})[0]>=400 and read(job["source"])==raw,"Original exposed or changed")
    print("PASS: explicit image selection, pixel-only copy, pending isolation, fresh approval, private original",flush=True)
