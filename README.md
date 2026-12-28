# عقارات العقبة

منصة عقارية عربية (RTL) متخصصة في العقارات داخل العقبة فقط، مبنية باستخدام Streamlit وSupabase.

## وظائف النسخة التطويرية

- عرض العقارات المعتمدة فقط مع البحث حسب النوع والعملية والمنطقة والسعر.
- استقبال إعلانات الملاك كطلبات مراجعة؛ لا يظهر أي إعلان قبل موافقة مدير.
- حفظ بيانات المالك والعنوان التفصيلي في أعمدة خاصة لا تظهر للزوار.
- رفع الصور إلى حاوية خاصة، وإصدار روابط موقعة مؤقتة بعد اعتماد العقار فقط.
- تسجيل دخول الإدارة عبر Supabase Auth.
- صلاحيات الإدارة من جدول admin_users، مع حساب تأسيسي بالبريد Amerbasuoni13@gmail.com.
- استقبال طلبات الباحثين عن عقار وإظهار العقارات المطابقة داخل لوحة الإدارة.
- استقبال استفسارات العملاء عن العقارات المنشورة.
- روابط مستقلة للإعلانات المعتمدة وملخص مشاركة جاهز للنسخ أو الإرسال اليدوي عبر واتساب. لا تُستعلم الروابط إلا من العرض العام المعتمد؛ لا ينشر التطبيق تلقائياً على أي قناة.

## إعداد Streamlit Secrets

أضف القيم التالية في Streamlit Cloud → App → Settings → Secrets. لا تضع المفاتيح في ملفات GitHub:

```toml
AQABA_ENVIRONMENT = "staging"
AQABA_PROJECT_REF = "YOUR_APPROVED_STAGING_REF"
SUPABASE_URL = "https://YOUR_APPROVED_STAGING_REF.supabase.co"
SUPABASE_PUBLISHABLE_KEY = "YOUR_STAGING_PUBLISHABLE_KEY"
# رابط HTTPS الصحيح للنسخة المستضافة الحالية (معاينة أو إنتاج بعد الموافقة):
PUBLIC_APP_URL = "https://your-preview.example.invalid/"
# اختياري: رقم التواصل التجاري المعتمد بصيغة دولية دون +، لا رقم المالك:
# CONTACT_WHATSAPP_NUMBER = "9627XXXXXXXX"
```

تتوقف النسخة قبل إنشاء اتصال إذا غاب أي إعداد ضروري أو لم يطابق العنوان المشروع المعتمد. قائمة `APPROVED_STAGING_REFS` في `deployment_config.py` فارغة عمداً حتى تجهيز مشروع اختبار مستقل والتحقق من أنه لا يحتوي على بيانات حقيقية؛ يضاف معرّفه بتعديل مراجع على فرع التطوير. لا تستخدم إعدادات الإنتاج في المعاينة. بعد موافقة النشر المستقلة فقط، يتطلب الإنتاج `AQABA_ENVIRONMENT = "production"` و`AQABA_PROJECT_REF` المطابق لمعرف مشروع الإنتاج و`SUPABASE_URL` الصريح و`AQABA_PRODUCTION_CONFIRM` بالقيمة `production:<project-ref>`. المفاتيح السرية وصلاحية service_role مرفوضة في التطبيق.

عند عدم ضبط PUBLIC_APP_URL لا تظهر أدوات المشاركة أو الاستفسار عبر واتساب. تأكد أن الرابط يخص النسخة التي تستخدمها، لا رابط الإنتاج في بيئة المعاينة. يفتح زر واتساب نافذة يختار المستخدم منها المستلم أو المجموعة وإرسال الرسالة بنفسه؛ ويمكن نسخ النص والرابط لنشرهما يدوياً في فيسبوك. لا يوجد ربط آلي بـ Meta في هذا الإصدار بعد.

يمكن استخدام SUPABASE_ANON_KEY بدلاً من SUPABASE_PUBLISHABLE_KEY إذا كان المشروع يستخدم مفتاح anon القديم.

## إعداد أول مدير

1. أنشئ مستخدماً في Supabase Authentication بالبريد Amerbasuoni13@gmail.com.
2. أكمل تأكيد البريد الإلكتروني إذا كان مفعلاً.
3. سجّل الدخول من قسم «دخول الإدارة» داخل التطبيق.
4. بعد أول دخول ناجح، يحفظ التطبيق المستخدم تلقائياً في public.admin_users.

لا يطلب التطبيق أو يحفظ service_role أو أي كلمة مرور داخل المستودع.

## تشغيل محلياً

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run App.py
```

## قاعدة البيانات

تم تطبيق migrations التالية على مشروع Supabase dbqjjxvftbvekjakzdkf:

- aqaba_v1_security_and_public_workflows
- replace_admin_properties_view_with_guarded_rpc
- limit_authenticated_property_reads_to_admins
- secure_single_private_property_image_bucket
- allow_private_address_on_owner_submission
- reduce_public_image_policy_overlap
- align_admin_users_with_active_membership
- optimize_admin_self_read_policy

RLS مفعّل على الجداول. لا تمنح anon صلاحية قراءة جدول properties بالكامل؛ القراءة العامة تمر من خلال published_properties وبأعمدة العرض فقط. يوجد ملف مرجعي موحّد للحالة النهائية في `supabase/changes/aqaba_v1_final_state.sql`؛ وهو مرجع للمراجعة وليس بديلاً عن سجل migrations الفعلي في Supabase.

## النشر

هذا فرع تطوير واختبار. لا يتم دمجه في main أو نشره إلى التطبيق التجاري قبل استكمال الاختبارات وإضافة مفاتيح الاتصال إلى Secrets والتحقق من حساب المدير.

حاوية الصور النشطة هي `property-images` وهي خاصة. تبقى الحاويتان القديمتان `pending-images` و`published-images` فارغتين وغير مستخدمتين؛ لم تُحذف لأن حذف بيانات Storage مباشرة عبر SQL محظور من Supabase.
