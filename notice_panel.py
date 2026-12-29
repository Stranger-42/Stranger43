"""Self-service UI for provisioned synthetic accounts only."""


def notice_panel(st, sb, subject):
    if not subject:
        return
    try:
        state = sb.rpc("my_notice_status", {}).execute().data
    except Exception:
        st.warning("تعذّر التحقق من حالة الإشعارات. أعد المحاولة لاحقاً.")
        return
    if state == "unavailable":
        return
    with st.expander("إشعارات عقارات العقبة عبر واتساب · اختبار"):
        st.caption("محاكاة فقط. التفعيل الحقيقي محجوب حتى الربط الرسمي مع Meta. لن تُرسل أي رسائل.")
        if state in ("inactive", "expired"):
            st.write("انتهت مهلة التحقق." if state == "expired" else "لا يوجد اشتراك نشط.")
            with st.form("notice_" + subject, clear_on_submit=True):
                agree = st.checkbox("أطلب الاشتراك في إشعارات العقارات عبر واتساب على وجهتي التجريبية.",
                                    value=False)
                request = st.form_submit_button("طلب التحقق التجريبي")
            if request:
                if not agree:
                    st.warning("يلزم اختيار الموافقة الصريحة لبدء التحقق.")
                    return
                try:
                    sb.rpc("request_notice_verification", {"p_confirmed": True}).execute()
                    st.rerun()
                except Exception:
                    st.error("تعذّر تسجيل الطلب.")
            return
        if state == "pending_verification":
            st.info("بانتظار محاكاة رسالة تأكيد واردة من رقم واتساب التجريبي المرتبط بحسابك خلال خمس دقائق. لا ترسل شيئاً.")
        elif state == "pending_review":
            st.info("اكتمل التحقق التجريبي. الاشتراك بانتظار مراجعة المدير.")
        elif state == "active_simulation":
            st.success("الاشتراك نشط في المحاكاة فقط.")
        else:
            st.warning("حالة غير متاحة.")
            return
        if st.button("سحب الاشتراك أو إلغاء الطلب", key="withdraw_notice_" + subject):
            try:
                if sb.rpc("withdraw_notice_opt_in", {"p_subject": subject}).execute().data is True:
                    st.rerun()
                else:
                    st.warning("لم يتأكد السحب. أعد المحاولة.")
            except Exception:
                st.error("تعذّر تأكيد السحب. أعد المحاولة.")
        st.button("تحديث الحالة", key="refresh_notice_" + subject)
