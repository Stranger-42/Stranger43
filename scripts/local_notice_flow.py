"""Isolated synthetic opt-in and delivery checks. No messaging client."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
from uuid import UUID, uuid4

from staging_smoke import API, require, review_fixture


def exercise_notices(anon, server, sessions, accounts, container):
    manager, user, inactive = (sessions[k] for k in ("active","ordinary","inactive"))
    subject = accounts["ordinary"][2]
    pid, proof = str(uuid4()), str(uuid4())
    scope = "whatsapp_listing_alerts"
    consent = dict(p_subject=subject, p_scope=scope, p_source="verified_inbound", p_proof=proof, p_confirmed=True)
    require(container.startswith("supabase_db_aqaba-ci-"), "Isolated stack required")

    def rpc(api, name, data):
        return api.call("POST", "/rest/v1/rpc/" + name, data)

    def register(api, **changes):
        return rpc(api, "record_notice_opt_in", {**consent, **changes})

    def revoke(api):
        return rpc(api, "withdraw_notice_opt_in", {"p_subject":subject})

    def count(table, where="true"):
        output = subprocess.check_output(["docker","exec",container,"psql","-X","-U","postgres",
            "-d","postgres","-Atc",f"select count(*) from private.{table} where {where}"], text=True)
        return int(output.strip())

    def change(state):
        if state == "approved":
            return review_fixture(manager, pid)
        status, _ = manager.rest("PATCH","properties",{"id":"eq."+pid},{"status":state},prefer="return=minimal")
        require(status in (200,204), f"Listing transition failed ({status})")

    # Runs after buyer submission, owner consent and WhatsApp draft tests.
    require(count("notice_permissions")==count("notice_destinations")==count("notice_deliveries")==0,
            "Implicit subscription from intake")
    for api in (anon, user, inactive, server):
        require(register(api)[0] in (401,403,404), "Unauthorized proof creation")
    require(revoke(inactive)[0] == 403, "Third-party revocation accepted")
    for bad in (dict(p_confirmed=False),dict(p_proof=None),dict(p_source="contacts"),
                dict(p_source="buyer_requests"),dict(p_scope="owner_publication")):
        require(register(manager, **bad)[0] == 400, "Invalid proof accepted")
    from local_notice_verification import VerificationFixture
    fixture = VerificationFixture(container, accounts)
    second = accounts["inactive"][2]
    def state(api):
        return rpc(api,"my_notice_status",{})
    def request(api):
        return rpc(api,"request_notice_verification",{"p_confirmed":True})
    require(state(anon)[0] in (401,403,404) and state(user)==(200,"inactive"),"Unverified status")
    require(rpc(user,"request_notice_verification",{"p_confirmed":False})[0]==400,"Consent defaulted")
    require(register(manager)[0]==409 and request(user)==(200,"pending_verification"),"Forged evidence")
    require(state(manager)==(200,"unavailable") and state(inactive)==(200,"inactive"),"Cross-user status")
    require(rpc(user,"my_notice_status",{"p_subject":second})[0]==404,"Subject override")
    token = fixture.issue(subject)
    for bad in ({"valid":False},{"sender":fixture.senders[second]},{"account":"101"},{"phone":"201"}):
        require(not fixture.inbound(subject,token,**bad),"Untrusted inbound accepted")
    require(not fixture.inbound(second,token) and not fixture.inbound(subject,"invalid"),"Binding mismatch")
    require(state(user)==(200,"pending_verification") and register(manager)[0]==409,"Premature activation")
    fixture.expire(subject)
    require(not fixture.inbound(subject,token) and state(user)==(200,"expired"),"Expired challenge accepted")
    require(request(user)==(200,"pending_verification"),"Renewal failed")
    discarded = fixture.issue(subject)
    require(revoke(user)==(200,True) and not fixture.inbound(subject,discarded),"Cancelled challenge accepted")
    require(request(user)==(200,"pending_verification"),"Fresh challenge failed")
    fresh = fixture.issue(subject)
    require(not fixture.inbound(subject,token),"Replayed old challenge")
    proof = fixture.inbound(subject,fresh)
    require(bool(proof) and not fixture.inbound(subject,fresh) and state(user)==(200,"pending_review"),
            "Single-use challenge failed")
    consent["p_proof"] = proof
    require(register(manager,p_subject=second)[0]==409 and register(user)[0]==403,"Proof reassigned")
    print("PASS: signed synthetic inbound, expiry, replay, binding, pending cancellation and proof isolation",flush=True)
    status, dest = register(manager)
    require(status==200 and str(UUID(dest))==dest and dest!=subject, f"Registration failed ({status})")
    restored = API(user.url,user.key,user.token)
    require(state(restored)==(200,"active_simulation") and state(inactive)==(200,"inactive"),
            "Restored session state leaked")
    require(register(manager)==(200,dest), "Replay changed destination")
    require(register(manager,p_proof=str(uuid4()))[0]==409, "Duplicate active subscription")
    status, other = register(manager,p_subject=second,p_proof=fixture.complete(inactive,second))
    require(status==200 and other!=dest, "Distinct destination lost")
    require(count("notice_permissions","withdrawn_at is null and proof_kind='explicit_opt_in'")==2,
            "Consent audit mismatch")
    for api in (anon, user, inactive, manager):
        for table in ("notice_destinations","notice_permissions","notice_deliveries","notice_fixture_bindings","notice_verifications"):
            require(api.rest("GET",table,{"select":"*"})[0] in (401,403,404), "Private table leaked")
            require(api.rest("POST",table,body={})[0] in (401,403,404), "Direct write exposed")

    listing = dict(id=pid, title="Synthetic notice test",property_type="villa",transaction_type="sale",
                   region="العقبة",price_jod=44000,owner_contact_phone="0000000000")
    require(anon.rest("POST","properties",body=listing,prefer="return=minimal")[0] in (200,201,204),
            "Fixture listing failed")

    def check(generation=1, destination=dest, stage=True, api=server):
        return rpc(api,"check_notice_delivery",dict(p_property=pid,p_generation=generation,
                                                    p_destination=destination,p_stage=stage))

    require(check()==(200,"ineligible"), "Pending listing eligible")
    change("approved")
    for api in (anon,user,inactive,manager):
        require(check(api=api)[0] in (401,403,404), "Worker method exposed")
    require(check(stage=False)==(200,"ineligible"), "Implicit delivery")
    def concurrent(_):
        return check(api=API(server.url,server.key,server.token))
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(list(pool.map(concurrent, range(2)))==[(200,"blocked")]*2, "Duplicate staging race")
    require(count("notice_deliveries")==1 and check(destination=other)==(200,"blocked"),
            "Destination uniqueness failed")
    code, jobs = manager.rest("GET","publication_jobs",{"property_id":"eq."+pid,"select":"*"})
    require(code==200 and len(jobs)==4 and all(j["state"]=="blocked" for j in jobs
            if j["channel"]=="whatsapp_customers") and
            all(j["state"]=="manual_share" for j in jobs if j["channel"] in ("facebook","whatsapp_groups")) and
            not any(x in str(jobs) for x in (dest,other,subject,proof,"0000000000","destination_id","permission_id")),
            "Publication metadata leaked or channel enabled")
    require(revoke(user)==(200,True) and revoke(user)==(200,True), "Self withdrawal failed")
    require(check(stage=False)==check()==(200,"ineligible") and check(destination=other)==(200,"blocked"),
            "Withdrawal barrier failed")
    require(state(restored)==(200,"inactive") and register(manager)[0]==409, "Withdrawn proof reused")
    require(register(manager,p_proof=fixture.complete(user,subject))==(200,dest) and check()==(200,"ineligible"),
            "Old generation revived")
    change("pending")
    require(count("notice_deliveries","state='cancelled'")==2, "Uncancelled delivery")
    change("approved")
    require(check()==(200,"ineligible") and check(2)==(200,"blocked"), "Generation mismatch")
    require(check(2,other)==(200,"blocked"), "Second destination blocked unexpectedly")
    require(revoke(manager)==(200,True) and check(2,stage=False)==(200,"ineligible"), "Manager withdrawal failed")
    require(count("notice_permissions","withdrawn_at is not null and withdrawn_by is not null")==2,
            "Missing withdrawal records")
    require(manager.rest("DELETE","properties",{"id":"eq."+pid},prefer="return=minimal")[0] in (200,204),
            "Synthetic removal failed")
    require(count("notice_deliveries","state='cancelled' and cancelled_at is not null")==4,
            "Delivery history or cancellation lost")
    print("PASS: explicit private opt-in, role isolation, self and manager withdrawal, no replay", flush=True)
    print("PASS: concurrent per-destination deduplication, blocked dispatch and generation cancellation", flush=True)

    # Separate synthetic listing. Calls to the private test function go only
    # through the disposable local Postgres Unix socket, never a public RPC.
    import json
    from notice_simulator import FakeProvider, Simulation
    provider = FakeProvider()
    pid = str(uuid4())
    require(register(manager,p_proof=fixture.complete(user,subject))==(200,dest), "Fresh fixture opt-in")
    require(anon.rest("POST","properties",body={**listing,"id":pid},prefer="return=minimal")[0] in (200,201,204),
            "Simulation listing failed")

    def journal(generation, destination):
        def step(action, attempt=None, receipt=None):
            require(action in ("inspect","prepare","start","known_failure","simulated_success"), "Bad action")
            def arg(value):
                return "null" if value is None else f"'{UUID(value)}'"
            sql = (f"select private.simulate_notice({arg(pid)},{int(generation)},{arg(destination)},"
                   f"'{action}',{arg(attempt)},{arg(receipt)})")
            result = subprocess.check_output(["docker","exec",container,"psql","-X","-U","postgres",
                "-d","postgres","-v","ON_ERROR_STOP=1","-Atc",sql], text=True)
            return json.loads(result)
        return step

    def stage(generation):
        change("approved")
        require(check(generation)==check(generation,other)==(200,"blocked"), "Missing blocked delivery")
        return journal(generation,dest), journal(generation,other)

    a,b = stage(1)
    for api in (anon,user,inactive,manager,server):
        require(api.rest("GET","notice_simulations",{"select":"*"})[0] in (401,403,404), "Private attempt leaked")
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: a("prepare"),range(2)))
    require(sorted(x["state"] for x in claims)==["prepared","refused"], "Concurrent preparation")
    first = next(x["attempt"] for x in claims if x["state"]=="prepared")
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: Simulation(a,provider).run(first,"accepted"),range(2)))
    require(sorted(outcomes)==["refused","simulated_success"] and provider.calls==[first], "Duplicate start")
    prior = None
    for index in range(1,4):
        job = b("prepare",prior)
        require(job["ordinal"]==index, "Wrong attempt number")
        prior = job["attempt"]
        require(Simulation(b,provider).run(prior,"known_failure")=="known_failure","Known failure lost")
    require(b("prepare",prior)["state"]=="refused" and a("inspect")["state"]=="simulated_success",
            "Partial failure or retry ceiling")
    require(check(1,stage=False)==check(1,other,False)==(200,"blocked"), "Real queue modified")
    print("PASS: private simulated partial failure, concurrent single start, retry cap and blocked channel",flush=True)

    change("pending")
    a,b = stage(2)
    lost = a("prepare")["attempt"]
    require(Simulation(a,provider).run(lost,"lost_ack")=="unknown", "Lost acknowledgement")
    require(a("prepare",lost)["state"]=="refused" and Simulation(a,provider).run(lost,"accepted")=="refused",
            "Unknown retried")
    require(Simulation(a,provider).recover()=="simulated_success" and provider.calls.count(lost)==1
            and a("inspect")["receipt"]==provider.lookup(lost), "Receipt recovery failed")
    uncertain = b("prepare")["attempt"]
    require(Simulation(b,provider).run(uncertain,"timeout")=="unknown" and
            Simulation(b,provider).recover()=="unknown" and b("prepare",uncertain)["state"]=="refused",
            "Missing receipt caused retry")
    print("PASS: restart and lookup-only recovery after lost acknowledgement, unresolved stays unknown",flush=True)

    change("pending")
    a,b = stage(3)
    prepared = a("prepare")["attempt"]
    require(revoke(user)==(200,True), "Self withdrawal")
    require(a("inspect")["state"]=="cancelled" and a("prepare")["state"]=="ineligible"
            and Simulation(a,provider).run(prepared,"accepted")=="ineligible", "Consent bypass")
    waiting = b("prepare")["attempt"]
    change("pending")
    require(b("inspect")["state"]=="cancelled" and b("prepare")["state"]=="ineligible"
            and Simulation(b,provider).run(waiting,"accepted")=="ineligible", "Approval bypass")
    require(prepared not in provider.calls and waiting not in provider.calls, "Cancelled attempt invoked")
    require(register(manager,p_proof=fixture.complete(user,subject))==(200,dest), "New permission failed")
    c,d = stage(4)
    require(a("prepare")["state"]==b("prepare")["state"]=="ineligible", "Old generation reused")
    for step, withdraw in ((c,lambda: revoke(manager)),(d,lambda: change("pending"))):
        attempt = step("prepare")["attempt"]
        require(Simulation(step,provider).run(attempt,"lost_ack")=="unknown", "In-flight fixture")
        withdraw()
        require(step("prepare")["state"]=="ineligible" and step("inspect")["state"]=="unknown",
                "Withdrawal erased uncertainty")
        require(Simulation(step,provider).recover()=="simulated_success" and provider.calls.count(attempt)==1,
                "Receipt reconciliation caused replay")
    require(count("notice_deliveries","state='blocked'")==0,"Cancellation changed by reconciliation")
    print("PASS: withdrawals before claim, after preparation and in-flight, generation fencing",flush=True)
