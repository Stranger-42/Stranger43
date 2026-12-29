import os
import uuid
from pathlib import Path

import streamlit as st
from supabase import Client, create_client
from whatsapp_review import review_widget
from notice_panel import notice_panel
from public_search import catalog
from aqaba_catalog import AREAS, PT
from deployment_config import validate_deployment
from listing_share import listing_id, listing_url, public_share_text, whatsapp_share_url

st.set_page_config(page_title="عقارات العقبة", page_icon="🏡", layout="wide")
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800&display=swap');
html,body,[class*="css"]{font-family:'Cairo',sans-serif;direction:rtl}
.stApp{background:#f7f5ef}.block-container{max-width:1180px;padding-top:1.2rem}
[data-testid="stSidebar"]{background:#0b2239}[data-testid="stSidebar"] *{color:#f7f5ef}
.hero{background:linear-gradient(120deg,#0b2239,#173d5c);border:1px solid #d4af37;border-radius:16px;padding:20px;color:white;margin-bottom:16px}
.hero h1{color:#f3d27a;margin:0 0 6px}.hero p{margin:0}.section{color:#0b2239;font-size:21px;font-weight:800;margin:12px 0}
div.stButton>button,div[data-testid="stFormSubmitButton"]>button{background:#0b2239;color:#f3d27a;border:1px solid #d4af37;border-radius:9px;font-weight:700;min-height:40px}
div[data-testid="stForm"]{background:white;border:1px solid #e5dcc4;border-radius:12px;padding:14px}
[class*="st-key-results_"] [data-testid="stHorizontalBlock"]{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;direction:rtl}
[class*="st-key-results_"] [data-testid="stColumn"]{width:100%!important;min-width:0!important}
[class*="st-key-results_"] button{width:100%;padding:5px 2px;min-height:48px}
[class*="st-key-results_"] button p{font:700 14px/1.6 Cairo,sans-serif;overflow-wrap:anywhere}
[class*="st-key-results_"] img{height:90px;object-fit:cover;border-radius:8px}
@media(max-width:480px){
.stMain .block-container{padding:4rem 12px}
.stMain [role=tablist]{flex-wrap:wrap;height:auto;gap:8px}
.stMain [role=tab]{min-height:44px}
.stMain div.stButton>button{min-height:44px}
}
</style>
""", unsafe_allow_html=True)

PT_AR = {v:k for k,v in PT.items()}
TT = {"بيع":"sale","إيجار":"rent"}
TT_AR = {v:k for k,v in TT.items()}
ADMIN_EMAIL = "amerbasuoni13@gmail.com"
IMG_TYPES = {"image/jpeg","image/png","image/webp"}


def secret(key, default=None):
    value = os.getenv(key)
    if value: return value
    try: return st.secrets.get(key, default)
    except Exception: return default


def client_for_session() -> Client | None:
    try:
        deployment = validate_deployment(secret)
    except ValueError:
        return None
    # A changed deployment must never inherit auth tokens from another project.
    if st.session_state.get("deployment_identity") != (deployment.mode, deployment.ref):
        for k in ("access_token", "refresh_token", "user_id", "user_email", "bootstrap_saved"):
            st.session_state.pop(k, None)
        st.session_state.deployment_identity = (deployment.mode, deployment.ref)
    client = create_client(deployment.url, deployment.key)
    access, refresh = st.session_state.get("access_token"), st.session_state.get("refresh_token")
    if access and refresh:
        try:
            client.auth.set_session(access, refresh)
            session = client.auth.get_session()
            if session:
                st.session_state.access_token, st.session_state.refresh_token = session.access_token, session.refresh_token
        except Exception:
            for k in ("access_token","refresh_token","user_id","user_email"): st.session_state.pop(k, None)
    return client


def money(value, rent=False):
    try: return f"{float(value):,.0f} د.أ" + (" (مدة الإيجار تُحدّد بالتواصل)" if rent else "")
    except (TypeError, ValueError): return "السعر عند التواصل"


def is_admin(sb):
    email, uid = st.session_state.get("user_email", "").lower(), st.session_state.get("user_id")
    if not uid: return False
    try:
        rows = sb.table("admin_users").select("active").eq("user_id",uid).limit(1).execute().data or []
    except Exception:
        return False
    if rows:
        return bool(rows[0].get("active"))
    if email == ADMIN_EMAIL:
        try:
            sb.table("admin_users").upsert({"user_id":uid,"display_name":"مدير المنصة","active":True},on_conflict="user_id").execute()
            return True
        except Exception:
            return False
    return False


def admin_login(sb):
    with st.sidebar.expander("🔐 تسجيل الدخول"):
        if st.session_state.get("user_id"):
            st.write(st.session_state.get("user_email"))
            if st.button("تسجيل الخروج"):
                try: sb.auth.sign_out()
                except Exception: pass
                for k in ("access_token","refresh_token","user_id","user_email","bootstrap_saved"): st.session_state.pop(k,None)
                st.rerun()
        else:
            with st.form("login"):
                email=st.text_input("البريد الإلكتروني")
                password=st.text_input("كلمة المرور",type="password")
                go=st.form_submit_button("دخول")
            if go:
                try:
                    res=sb.auth.sign_in_with_password({"email":email.strip(),"password":password})
                    st.session_state.access_token=res.session.access_token
                    st.session_state.refresh_token=res.session.refresh_token
                    st.session_state.user_id=res.user.id
                    st.session_state.user_email=res.user.email or email.strip().lower()
                    st.rerun()
                except Exception: st.error("تعذر الدخول. تحقق من بيانات الحساب وتأكيد البريد.")


def signed_image(sb, bucket, path, seconds=120):
    try:
        result=sb.storage.from_(bucket).create_signed_url(path,seconds)
        return result.get("signedURL") or result.get("signedUrl")
    except Exception: return None


def submit_listing(sb, data, files):
    pid=str(uuid.uuid4())
    # Public submissions must not request read access to pending or private rows.
    sb.table("properties").insert({"id":pid,**data}, returning="minimal").execute()
    errors=[]
    for i,f in enumerate(files or []):
        if f.type not in IMG_TYPES or len(f.getvalue())>8*1024*1024:
            errors.append(f.name); continue
        ext=Path(f.name).suffix.lower() or {"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}[f.type]
        path=f"incoming/{pid}/{uuid.uuid4().hex}{ext}"
        try:
            sb.storage.from_("property-images").upload(path,f.getvalue(),{"content-type":f.type,"upsert":"false"})
            sb.table("property_images").insert({"property_id":pid,"bucket_id":"property-images","object_path":path,"is_cover":i==0,"sort_order":i,"alt_text":"صورة عقار"}, returning="minimal").execute()
        except Exception as e: errors.append(f"{f.name}: {e}")
    st.success("استلمنا إعلانك. سيبقى قيد المراجعة ولن يظهر قبل موافقة الإدارة.")
    if errors: st.warning("تعذر رفع بعض الصور: "+" | ".join(errors))


def public_page(sb):
    st.markdown('<div class="section">العقارات المنشورة في العقبة</div>',unsafe_allow_html=True)
    raw_listing = st.query_params.get("listing")
    selected_listing = listing_id(raw_listing) if raw_listing else None
    if raw_listing and not selected_listing:
        st.warning("رابط العقار غير صالح.")
    if raw_listing:
        if st.button("عرض جميع العقارات", key="clear_listing_link"):
            st.query_params.pop("listing", None)
            st.rerun()
    filters = {}
    if not raw_listing:
        c1,c2,c3=st.columns(3)
        with c1: q=st.text_input("بحث بالكلمات")
        with c2: typ=st.selectbox("نوع العقار",["الكل"]+list(PT))
        with c3: area=st.selectbox("المنطقة",["كل العقبة"]+AREAS)
        trans=st.selectbox("العملية",["الكل"]+list(TT))
        st.caption("اختر بيع أو إيجار لتحديد السعر. الصفر يعني دون حد.")
        left,right=st.columns(2)
        with left:
            low=st.number_input("أقل سعر بالدينار",0,step=100,disabled=trans=="الكل",key=f"low_{trans}")
            small=st.number_input("أقل مساحة بالمتر المربع",0,step=10)
        with right:
            high=st.number_input("أعلى سعر بالدينار",0,step=100,disabled=trans=="الكل",key=f"high_{trans}")
            large=st.number_input("أعلى مساحة بالمتر المربع",0,step=10)
        if (high and low>high) or (large and small>large):
            st.warning("الحد الأدنى يجب ألا يتجاوز الحد الأعلى.")
            return
        filters=dict(kind=PT.get(typ),operation=TT.get(trans),words=q,
                     district=None if area=="كل العقبة" else area,
                     price=(low,high),size=(small,large))
    try:
        rows = [] if raw_listing and not selected_listing else catalog(sb,listing=selected_listing,**filters)
    except Exception:
        st.error("تعذر تحميل العقارات. حاول مجدداً.")
        return
    if raw_listing and not rows:
        st.info("هذا العقار غير متاح للعامة حالياً.")
    if len(rows)>200:
        st.caption("نعرض أحدث 200 نتيجة. حدّد نطاقاً أضيق لعرض نتائج أخرى.")
        rows=rows[:200]
    else:
        st.caption(f"عدد النتائج: {len(rows)}")
    if not raw_listing:
        for offset in range(0, len(rows), 3):
            with st.container(key=f"results_{offset}"):
                columns = st.columns(3)
                for col, item in zip(columns, rows[offset:offset+3]):
                    with col:
                        cover = sb.table("published_property_images").select("object_path").eq("property_id",item["id"]).order("sort_order").limit(1).execute().data or []
                        if cover:
                            url = signed_image(sb,"property-images",cover[0]["object_path"])
                            if url: st.image(url, width="stretch")
                        kind = PT_AR.get(item["property_type"],"عقار")
                        operation = TT_AR.get(item["transaction_type"],"")
                        price = money(item.get("price_jod")).split(" (")[0]
                        label = f"{kind} {operation}  \n{item.get('neighborhood') or 'العقبة'}  \n{price}  \nالتفاصيل"
                        if st.button(label, key=f"details_{item['id']}", width="stretch"):
                            st.query_params["listing"] = item["id"]
                            st.rerun()
        return
    for p in rows:
        with st.container(border=True):
            imgs=sb.table("published_property_images").select("object_path").eq("property_id",p["id"]).order("sort_order").execute().data or []
            for image in imgs:
                url=signed_image(sb,"property-images",image["object_path"])
                if url: st.image(url,use_container_width=True)
            st.subheader(p["title"])
            st.write(f"{PT_AR.get(p['property_type'],'عقار')} {TT_AR.get(p['transaction_type'],'')} · {p.get('neighborhood') or 'العقبة'}")
            st.markdown(f"### {money(p.get('price_jod'),p.get('transaction_type')=='rent')}")
            if p.get("disclosed_value_jod"):
                st.write("تقييم الإدارة التقديري · "+money(p["disclosed_value_jod"]))
            meta=[]
            if p.get("area_sqm"): meta.append(f"المساحة {p['area_sqm']} م²")
            if p.get("bedrooms"): meta.append(f"غرف النوم {p['bedrooms']}")
            if p.get("bathrooms"): meta.append(f"الحمامات {p['bathrooms']}")
            if p.get("floor"): meta.append(f"الطابق {p['floor']}")
            if meta: st.caption(" | ".join(meta))
            st.write(p.get("description") or "لا توجد تفاصيل إضافية.")
            share_text = public_share_text(p, secret("PUBLIC_APP_URL"))
            if share_text:
                with st.expander("مشاركة الإعلان المعتمد"):
                    st.code(share_text, language=None)
                    st.link_button("مشاركة عبر واتساب", whatsapp_share_url(share_text), use_container_width=True)
                    st.caption("يمكن نسخ الملخص والرابط لنشرهما يدوياً في فيسبوك أو أي مجموعة مصرح بها.")
                contact_number = secret("CONTACT_WHATSAPP_NUMBER")
                contact_link = whatsapp_share_url("مرحباً، أريد الاستفسار عن هذا العقار:\n" + listing_url(secret("PUBLIC_APP_URL"), p["id"]), contact_number) if contact_number else None
                if contact_link:
                    st.link_button("استفسار عبر واتساب", contact_link, use_container_width=True)
            with st.expander("استفسر عن العقار"):
                with st.form(f"inq_{p['id']}"):
                    name=st.text_input("اسمك")
                    phone=st.text_input("رقم هاتفك *")
                    msg=st.text_area("رسالتك")
                    send=st.form_submit_button("إرسال")
                if send:
                    if not phone.strip(): st.warning("رقم الهاتف مطلوب")
                    else:
                        try:
                            sb.table("property_inquiries").insert({"property_id":p["id"],"customer_name":name or None,"customer_phone":phone.strip(),"message":msg or None,"source":"website"}, returning="minimal").execute()
                            st.success("تم إرسال استفسارك.")
                        except Exception as e: st.error(f"تعذر الإرسال: {e}")


def listing_form(sb):
    st.markdown('<div class="section">أضف عقارك في العقبة</div>',unsafe_allow_html=True)
    st.caption("كل إعلان يخضع لمراجعة الإدارة قبل النشر.")
    with st.form("listing",clear_on_submit=True):
        a,b=st.columns(2)
        with a:
            title=st.text_input("عنوان الإعلان *")
            typ=st.selectbox("نوع العقار",list(PT))
            trans=st.selectbox("بيع أم إيجار؟",list(TT))
            area=st.selectbox("المنطقة / الحي",AREAS)
            price=st.number_input("السعر بالدينار *",min_value=1,value=None,step=100)
            sqm=st.number_input("المساحة م²",min_value=0.0,value=0.0,step=5.0)
        with b:
            rooms=st.number_input("غرف النوم",0,30,0)
            baths=st.number_input("الحمامات",0,20,0)
            floor=st.text_input("الطابق")
            address=st.text_input("العنوان التفصيلي (خاص بالإدارة)")
            owner=st.text_input("اسم المالك *")
            phone=st.text_input("هاتف المالك *")
        email=st.text_input("بريد المالك")
        desc=st.text_area("تفاصيل العقار")
        files=st.file_uploader("صور العقار JPG / PNG / WEBP (حتى 8MB للصورة)",type=["jpg","jpeg","png","webp"],accept_multiple_files=True)
        agree=st.checkbox("أؤكد أنني صاحب العقار أو مخوّل بعرضه وأن البيانات صحيحة.")
        send=st.form_submit_button("إرسال الإعلان للمراجعة",use_container_width=True)
    if send:
        if not price or not title.strip() or not owner.strip() or not phone.strip() or not agree:
            st.error("أكمل السعر والعنوان واسم المالك والهاتف وأكد صحة البيانات."); return
        data={"title":title.strip(),"property_type":PT[typ],"transaction_type":TT[trans],"region":"العقبة","neighborhood":area,"price_jod":int(price),"area_sqm":sqm or None,"bedrooms":rooms or None,"bathrooms":baths or None,"floor":floor or None,"address_private":address or None,"owner_contact_name":owner.strip(),"owner_contact_phone":phone.strip(),"owner_contact_email":email or None,"description":desc or None}
        try: submit_listing(sb,data,files)
        except Exception as e: st.error(f"تعذر حفظ الإعلان: {e}")


def buyer_form(sb):
    st.markdown('<div class="section">ابحث عن عقار في العقبة</div>',unsafe_allow_html=True)
    with st.form("buyer",clear_on_submit=True):
        a,b=st.columns(2)
        with a:
            name=st.text_input("الاسم *")
            phone=st.text_input("الهاتف *")
            typ=st.selectbox("نوع العقار المطلوب",list(PT),index=None)
            trans=st.selectbox("شراء أم استئجار؟",list(TT),index=None)
        with b:
            area=st.selectbox("المنطقة المفضلة",["لا يوجد تفضيل"]+AREAS)
            low=st.number_input("الميزانية من",min_value=0,value=0,step=500)
            high=st.number_input("الميزانية إلى",min_value=0,value=0,step=500)
            small=st.number_input("المساحة المطلوبة من م²",min_value=0,step=10)
            large=st.number_input("المساحة المطلوبة إلى م²",min_value=0,step=10)
            st.caption("الصفر يعني دون حد للميزانية أو المساحة.")
        details=st.text_area("تفاصيل أخرى")
        send=st.form_submit_button("إرسال طلب البحث")
    if send:
        if not name.strip() or not phone.strip(): st.error("الاسم والهاتف مطلوبان."); return
        if not typ or not trans: st.error("اختر نوع العقار والعملية."); return
        if (high and high<low) or (large and large<small): st.error("الحد الأعلى أقل من الحد الأدنى."); return
        try:
            sb.table("buyer_requests").insert({"buyer_name":name.strip(),"buyer_phone":phone.strip(),"property_type":PT[typ],"transaction_type":TT[trans],"region":"العقبة","neighborhood":None if area=="لا يوجد تفضيل" else area,"area_min_sqm":small or None,"area_max_sqm":large or None,"budget_min_jod":low or None,"budget_max_jod":high or None,"details":details or None}, returning="minimal").execute()
            st.success("تم استلام طلبك وسنراجعه ونطابقه مع العقارات المناسبة.")
        except Exception: st.error("تعذر إرسال الطلب.")


def whatsapp_review_panel(sb):
    manager = is_admin(sb)
    if not manager: return
    st.caption("الرسائل خاصة بالإدارة. إدخال التفاصيل العامة يتم يدوياً بعد التحقق من المالك؛ لا تُنشر الرسالة الأصلية.")
    try:
        messages=sb.table("whatsapp_messages").select("id,source_account_id,source_phone_number_id,sender_phone,message_text,source_kind,processing_status,property_id,received_at").not_.is_("source_account_id","null").order("received_at",desc=True).limit(100).execute().data or []
    except Exception:
        st.info("صندوق الواتساب التجريبي غير متاح في هذه البيئة.")
        return
    if not messages: st.info("لا توجد رسائل واردة.")
    def load_audio(ids):
        return sb.rpc("preview_wa_audio", {"p_messages": ids, "p_confirmed": True}).execute().data
    selected = review_widget(st, messages, manager=manager, load=load_audio)
    for msg in messages:
        mid=msg["id"]
        with st.expander(f"رسالة {mid[:8]} · {msg.get('source_kind') or '—'} · {msg.get('processing_status') or '—'} · {msg.get('received_at') or ''}"):
            st.text(msg.get("message_text") or "لا يوجد نص متاح")
            st.caption(f"معرّف المرسل الخاص: {msg.get('sender_phone') or '—'}")
            if msg.get("property_id") or msg.get("processing_status")=="processed":
                st.info("عولجت هذه الرسالة مسبقاً؛ لا يتم إنشاء مسودة مكررة.")
                continue
            if msg.get("processing_status") not in ("received","processing","failed"):
                continue
            if msg.get("source_kind") in ("image","audio"):
                st.caption("تتطلب المعاينة اكتمال معالجة الوسائط الخاصة. لا تُرفق الملفات بالمسودة تلقائياً.")
    if not selected:
        return
    st.caption(f"مسودة واحدة من {len(selected)} رسالة محددة. لا تُنسخ بيانات المصدر.")
    with st.form("wa_draft_" + "_".join(selected)):
        title=st.text_input("عنوان عام *",max_chars=120)
        typ=st.selectbox("نوع العقار",list(PT),index=None)
        operation=st.selectbox("بيع أم إيجار",list(TT),index=None)
        area=st.selectbox("الحي",AREAS,index=None)
        price=st.number_input("السعر بالدينار *",min_value=1,value=None,step=500)
        sqm=st.number_input("المساحة م²",min_value=0.0,value=0.0,step=5.0)
        desc=st.text_area("وصف عام محرر (بدون رقم هاتف أو عنوان خاص)",max_chars=4000)
        owner=st.text_input("اسم المالك الخاص *",max_chars=120)
        phone=st.text_input("هاتف المالك الخاص *",max_chars=25)
        address=st.text_input("العنوان التفصيلي الخاص",max_chars=500)
        kinds = {"كتابي":"written", "شفهي":"verbal", "موثّق بمستند":"documented"}
        kind = st.selectbox("نوع إذن المالك الخاص", list(kinds), index=None)
        consent=st.checkbox("تحققت من إذن المالك ومن أن الحقول العامة لا تحتوي على معلومات خاصة.")
        create=st.form_submit_button("إنشاء مسودة للمراجعة",use_container_width=True)
    if create:
        if not all((typ, operation, area, price, kind)) or not consent or not title.strip() or not owner.strip() or not phone.strip():
            st.warning("أكمل البيانات وأكد إذن المالك.")
            return
        try:
            sb.rpc("create_whatsapp_draft",{"p_messages":selected,
                "p_group_confirmed":True,"p_consent_kind":kinds[kind],"p_title":title.strip(),
                "p_property_type":PT[typ],"p_transaction_type":TT[operation],"p_neighborhood":area,
                "p_price_jod":price,"p_owner_name":owner.strip(),"p_owner_phone":phone.strip(),
                "p_permission_confirmed":consent,"p_description":desc or None,
                "p_area_sqm":sqm or None,"p_address_private":address or None}).execute()
            st.success("حُفظت المسودة قيد المراجعة، ولم تُنشر.")
            st.rerun()
        except Exception:
            st.error("تعذر حفظ المسودة. تحقق من البيانات وحالة الرسالة.")



def publication_panel(sb, properties):
    st.caption("التسجيل هنا لا يعني إرسالاً إلى المنصات الخارجية. النشر الخارجي الآلي غير مفعّل.")
    try:
        jobs=sb.table("publication_jobs").select("property_id,channel,state,approval_generation,updated_at").order("updated_at",desc=True).limit(400).execute().data or []
    except Exception:
        st.info("طابور النشر التجريبي غير متاح في هذه البيئة.")
        return
    channel_ar={"website":"الموقع","facebook":"فيسبوك","whatsapp_groups":"مجموعات واتساب","whatsapp_customers":"إشعارات العملاء"}
    state_ar={"published":"منشور على الموقع","manual_share":"مشاركة يدوية","blocked":"الإرسال محجوب","cancelled":"ملغى"}
    by_id={p["id"]:p for p in properties}
    if not jobs: st.info("لا توجد إعلانات معتمدة في الطابور.")
    for job in jobs:
        p=by_id.get(job["property_id"],{})
        st.write(f"{p.get('title') or job['property_id']} · {channel_ar.get(job['channel'],job['channel'])} · {state_ar.get(job['state'],job['state'])}")
        if job["state"]=="manual_share" and p.get("status")=="approved":
            share=public_share_text(p,secret("PUBLIC_APP_URL"))
            if share and job["channel"]=="whatsapp_groups":
                st.link_button("فتح المشاركة يدوياً",whatsapp_share_url(share),use_container_width=True)
            elif share and job["channel"]=="facebook":
                st.code(share,language=None)


def remember_review(listing, revision):
    st.session_state["approval_request"] = (listing, revision)


def remember_image_choice(pid, mid, revision, checkbox):
    if st.session_state.get(checkbox) is True:
        st.session_state["image_choice"] = (pid, mid, revision)


def image_choices(sb, listing):
    if listing.get("submission_source") != "whatsapp" or listing["status"] != "pending":
        return
    pid, revision = listing["id"], listing["updated_at"]
    try:
        rows = sb.rpc("list_wa_review_images", {
            "p_listing": pid, "p_expected": revision}).execute().data
    except Exception:
        st.caption("تعذّر تحميل صور واتساب المؤهلة.")
        return
    if not rows:
        return
    with st.expander("اختيار صورة واتساب للمراجعة", expanded=any(row["requested"] for row in rows)):
        st.caption("معاينة النسخة تتطلب تفعيل عامل آمن. الاختيار وحده لا ينسخ الصورة ولا ينشرها.")
        for index, row in enumerate(rows, 1):
            mid = row["message_id"]
            label = f"صورة {index} · {mid[:8]}"
            if row["requested"]:
                st.info(label + " · سُجّل الطلب بانتظار المعالجة")
                st.button("إلغاء طلب الصورة", key=f"cancel_choice_{pid}_{mid}_{revision}",
                          on_click=remember_cancel_image, args=(pid,mid,revision))
                continue
            st.write(label + " · مؤهلة للاختيار")
            key = f"wa_choice_{pid}_{mid}_{revision}"
            confirmed = st.checkbox("أؤكد اختيار هذه الصورة للمراجعة", value=False, key=key)
            st.button("تسجيل اختيار الصورة", key=key+"_submit", disabled=not confirmed,
                      on_click=remember_image_choice, args=(pid,mid,revision,key), width="stretch")


def remember_cancel_image(pid, mid, revision):
    st.session_state["cancel_image"] = (pid,mid,revision)


def valuation_panel(sb, listing):
    args = {"p_listing":listing["id"], "p_expected":listing["updated_at"]}
    try:
        v = sb.rpc("review_valuation", args).execute().data
        args["p_version"] = v["version"]
    except Exception:
        st.warning("تعذّر التحقق من التقييم. حدّث الصفحة قبل الاعتماد.")
        return False
    key = f"val_{listing['id']}_{listing['updated_at']}_{v['version']}"
    pending = listing["status"] == "pending"
    label = "التقييم المقرر عرضه بعد الاعتماد" if pending else "التقييم المنشور"
    st.write(label + " · " + (money(v["snapshot"]) if v["snapshot"] else "مخفي"))
    with st.form(key):
        amount = st.number_input("التقييم الداخلي بالدينار", min_value=1, max_value=99999999999,
                                 value=v["amount"], step=1, key=key+"_amount")
        notes = st.text_area("ملاحظات التقييم الخاصة", value=v["notes"] or "", max_chars=1000, key=key+"_notes")
        st.caption("الحفظ الخاص يلغي اختيار الإظهار للمسودة. النسخة المنشورة تبقى ثابتة حتى السحب.")
        save = st.form_submit_button("حفظ التقييم الخاص")
    if save:
        if not amount:
            st.warning("أدخل قيمة صحيحة بالدينار.")
            return False
        args.update(p_action="save", p_amount=amount, p_notes=notes)
    elif pending and v["amount"]:
        if v["snapshot"]:
            if st.button("إخفاء التقييم", key=key+"_hide"):
                args["p_action"]="hide"
        elif st.button("اختيار إظهار القيمة المحفوظة بعد الاعتماد · "+money(v["amount"]), key=key+"_show"):
            args["p_action"]="show"
    if "p_action" in args:
        try:
            if sb.rpc("review_valuation", args).execute().data is True:
                st.rerun()
        except Exception:
            pass
        st.warning("تعذّر حفظ القرار. أعد تحميل النسخة وراجعها.")
        return False
    return True


def admin_page(sb):
    cancel = st.session_state.pop("cancel_image", None)
    if cancel:
        try:
            result = sb.rpc("cancel_wa_review_image", {
                "p_listing":cancel[0], "p_message":cancel[1], "p_expected":cancel[2]}).execute()
            if result.data is True:
                st.info("أُلغي طلب الصورة. راجع اختيارات النسخة الجديدة.")
            else:
                st.warning("تغيّرت حالة الطلب أو المسودة. راجع الحالة مجدداً.")
        except Exception:
            st.error("تعذّر تأكيد إلغاء الطلب.")
    choice = st.session_state.pop("image_choice", None)
    if choice:
        try:
            ok = sb.rpc("select_wa_review_image", {
                "p_listing":choice[0], "p_message":choice[1], "p_expected":choice[2],
                "p_confirm":True}).execute().data
            if ok is True:
                st.info("سُجّل طلب المراجعة فقط. لم تُنسخ الصورة أو تُنشر.")
            else:
                st.warning("تغيّرت المسودة أو لم تعد الصورة متاحة للاختيار. راجع الحالة مجدداً.")
        except Exception:
            st.error("تعذّر تأكيد طلب الصورة. تحقّق من الحالة والصلاحيات.")
    request = st.session_state.pop("approval_request", None)
    if request:
        try:
            result = sb.rpc("approve_reviewed_property", {
                "p_listing": request[0], "p_expected": request[1]}).execute()
            if result.data is True:
                st.success("تم اعتماد الإعلان للموقع.")
            else:
                st.warning("تغيّرت نسخة الإعلان أو حالته. راجع البيانات والصور من جديد قبل الاعتماد.")
        except Exception:
            st.error("تعذّر تأكيد الاعتماد. حدّث الصفحة وتحقق من حالة الإعلان وصلاحياتك.")
    st.markdown('<div class="section">لوحة الإدارة</div>',unsafe_allow_html=True)
    try:
        props=sb.table("properties").select("*").order("submitted_at",desc=True).limit(300).execute().data or []
        reqs=sb.table("buyer_requests").select("*").order("created_at",desc=True).limit(300).execute().data or []
        inquiries=sb.table("property_inquiries").select("*").order("created_at",desc=True).limit(300).execute().data or []
    except Exception as e: st.error(f"تعذر تحميل لوحة الإدارة: {e}"); return
    pending=[p for p in props if p["status"]=="pending"]
    x,y,z=st.columns(3); x.metric("قيد المراجعة",len(pending)); y.metric("منشور",sum(p["status"]=="approved" for p in props)); z.metric("طلبات الباحثين",len(reqs))
    t1,t2,t3,t4,t5=st.tabs(["مراجعة الإعلانات","طلبات الباحثين والمطابقة","استفسارات العملاء","وارد واتساب","طابور النشر"])
    with t1:
        with st.expander("سحب إعلان منشور لإعادة المراجعة"):
            st.caption("يختفي الإعلان من الموقع وتُلغى مهام النشر الحالية حتى اعتماد نسخة جديدة.")
            for listing in props:
                if listing["status"] != "approved":
                    continue
                if st.button(f"سحب #{listing['listing_number']} · {listing['title']}",
                             key=f"withdraw_{listing['id']}_{listing['updated_at']}"):
                    try:
                        result = sb.table("properties").update({"status":"pending"}).eq(
                            "id", listing["id"]).eq("status","approved").eq("updated_at",listing["updated_at"]).execute()
                        if result.data:
                            st.rerun()
                        st.warning("تغيّر الإعلان. حدّث الصفحة قبل السحب.")
                    except Exception:
                        st.error("تعذّر سحب الإعلان.")
        approved = {p["id"]:p for p in props if p["status"]=="approved"}
        if approved:
            with st.expander("التقييم الخاص للإعلانات المنشورة"):
                chosen = st.selectbox("اختر إعلاناً",list(approved),index=None,
                    format_func=lambda i: f"#{approved[i]['listing_number']} · {approved[i]['title']}")
                if chosen:
                    valuation_panel(sb, approved[chosen])
        if not pending: st.info("لا توجد إعلانات بانتظار المراجعة.")
        for p in pending:
            with st.expander(f"{p['title']} — #{p.get('listing_number','')}",expanded=True):
                st.write(f"المالك: {p.get('owner_contact_name')} · {p.get('owner_contact_phone')}")
                st.write(f"العنوان الخاص: {p.get('address_private') or '—'}")
                st.write(f"{PT_AR.get(p['property_type'])} / {TT_AR.get(p['transaction_type'])} · {p.get('neighborhood')} · {money(p.get('price_jod'),p['transaction_type']=='rent')}")
                st.write(p.get("description") or "")
                imgs=sb.table("property_images").select("object_path").eq("property_id",p["id"]).execute().data or []
                images_ready = valuation_panel(sb, p)
                for im in imgs:
                    url=signed_image(sb,"property-images",im["object_path"],120)
                    if url: st.image(url,width=240)
                    else:
                        images_ready = False
                        st.warning("تعذّر تحميل الصورة للمراجعة.")
                image_choices(sb, p)
                note=st.text_input("ملاحظة الرفض",key=f"note_{p['id']}")
                c1,c2=st.columns(2)
                with c1:
                    st.button("موافقة ونشر", key=f"ok_{p['id']}_{p['updated_at']}",
                              on_click=remember_review, args=(p["id"], p["updated_at"]),
                              disabled=not images_ready, use_container_width=True)
                with c2:
                    if st.button("رفض الإعلان",key=f"no_{p['id']}",use_container_width=True):
                        try:
                            sb.table("properties").update({"status":"rejected","admin_notes":note or "مرفوض بعد المراجعة"}).eq("id",p["id"]).execute()
                            st.rerun()
                        except Exception as e: st.error(f"تعذر الرفض: {e}")
    with t2:
        st.caption("المطابقة داخلية فقط. غياب الحي أو أحد الحدود يعني عدم تقييد هذا الحقل. عند طلب مساحة نستبعد العقار مجهول المساحة.")
        for r in reqs:
            with st.expander(f"{r['buyer_name']} · {r['buyer_phone']} · {r['status']}"):
                st.write(f"المطلوب: {PT_AR.get(r['property_type'])} / {TT_AR.get(r['transaction_type'])} · {r.get('neighborhood') or 'كل العقبة'}")
                if r["status"] == "matched":
                    chosen=next((p for p in props if p["id"]==r.get("matched_listing") and p["status"]=="approved"),None)
                    if chosen:
                        st.write(f"العقار المطابق #{chosen['listing_number']} · {chosen['title']}")
                if r["status"] != "pending":
                    continue
                if not st.checkbox("عرض العقارات المطابقة",key=f"show_matches_{r['id']}"):
                    continue
                try:
                    candidates=sb.rpc("buyer_candidates",{"p_request":r["id"]}).limit(20).execute().data or []
                    if not candidates:
                        st.info("لا توجد مطابقة حالياً.")
                    for p in candidates:
                        st.write(f"#{p['number_label']} — {p['title']} — {money(p['price'],r['transaction_type']=='rent')}")
                        if p["sqm"] is not None:
                            st.write(f"{p['sqm']} م²")
                        if st.button("تسجيل المطابقة",key=f"match_{r['id']}_{p['listing']}_{p['generation']}"):
                            saved=sb.table("buyer_requests").update({
                                "status":"matched","matched_listing":p["listing"],
                                "matched_generation":p["generation"]}).eq("id",r["id"]).eq("status","pending").execute()
                            if saved.data:
                                st.rerun()
                            st.warning("تغيّر الطلب. حدّث النتائج.")
                    if len(candidates)==20:
                        st.caption("تظهر أحدث 20 مطابقة فقط.")
                except Exception:
                    st.warning("تعذّر تأكيد المطابقة. حدّث الطلب والإعلانات.")
    with t3:
        for i in inquiries:
            with st.container(border=True):
                st.write(f"{i.get('customer_name') or 'عميل'} · {i.get('customer_phone')} · {i.get('property_id')}")
                st.write(i.get("message") or "بدون رسالة")

    with t4: whatsapp_review_panel(sb)
    with t5: publication_panel(sb,props)


sb=client_for_session()
st.markdown('<div class="hero"><h1>عقارات العقبة</h1><p>منصة متخصصة لبيع وتأجير الأراضي والشقق والفلل والمحلات داخل العقبة.</p></div>',unsafe_allow_html=True)
if Path("banner.jpg").exists(): st.image("banner.jpg",use_container_width=True)
if not sb:
    st.error("إعدادات الاتصال غير مكتملة أو غير مطابقة للبيئة المعتمدة. راجع إعدادات Secrets ودليل الإعداد؛ لم يبدأ الاتصال بقاعدة البيانات."); st.stop()
admin_login(sb)
if secret("AQABA_NOTICE_SIMULATION") == "isolated-test":
    notice_panel(st, sb, st.session_state.get("user_id"))
if st.session_state.get("user_id") and is_admin(sb):
    st.sidebar.success("تم تفعيل صلاحيات الإدارة")
    admin_page(sb)
    st.divider()
public_page(sb)
st.divider()
a,b=st.tabs(["📢 إضافة عقار","🔎 طلب بحث عن عقار"])
with a: listing_form(sb)
with b: buyer_form(sb)
st.caption("كل إعلان يخضع لموافقة الإدارة قبل ظهوره للزوار.")
