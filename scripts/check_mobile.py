"""Run mobile_fixture.py on loopback port 8537 with Streamlit, then python scripts/check_mobile.py (requires playwright and chromium)."""
from pathlib import Path
from tempfile import mkdtemp
import os
from playwright.sync_api import sync_playwright

out = Path(mkdtemp(prefix="aqaba-"))
print(out, flush=True)
url = "http://127.0.0.1:8537"


def shot(name):
    page.wait_for_timeout(400)
    page.screenshot(path=out / f"{w}-{name}.png")
    width = page.evaluate("Math.max(document.documentElement.scrollWidth,document.querySelector('.stMain').scrollWidth)")
    print(w, name, width, flush=True)
    assert width <= w and not page.locator('[data-testid="stException"]').count()


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),args=["--disable-gpu"])
    for w,h in [(360,800),(390,844),(430,932)]:
        page = browser.new_page(viewport=dict(width=w,height=h),is_mobile=True,has_touch=True)
        page.set_default_timeout(10000)
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(url+"/") else r.abort())
        if os.getenv("CHECK_IMAGE_CHOICE") == "1":
            page.goto(url+"?manager=1")
            page.get_by_text("موافقة ونشر").wait_for()
            toggle = page.get_by_text("اختيار صورة واتساب للمراجعة")
            toggle.evaluate("e=>e.scrollIntoView({block:'center'})")
            shot("closed")
            toggle.tap()
            button = page.get_by_role("button",name="تسجيل اختيار الصورة")
            assert button.is_disabled()
            page.get_by_text("أؤكد اختيار هذه الصورة للمراجعة").tap()
            button.evaluate("e=>e.scrollIntoView({block:'center'})")
            shot("choice")
            button.tap()
            page.get_by_text("سُجّل طلب المراجعة فقط",exact=False).wait_for()
            page.get_by_text("بانتظار المعالجة",exact=False).evaluate("e=>e.scrollIntoView({block:'center'})")
            assert not button.count() and "wa-private-media" not in page.locator("body").inner_text()
            shot("requested")
            page.get_by_role("button",name="إلغاء طلب الصورة").tap()
            page.get_by_text("أُلغي طلب الصورة",exact=False).wait_for()
            if not page.get_by_text("مؤهلة للاختيار",exact=False).is_visible():
                toggle.evaluate("e=>e.scrollIntoView({block:'center'})")
                toggle.tap()
            page.get_by_text("مؤهلة للاختيار",exact=False).wait_for()
            shot("cancelled")
            page.close()
            continue
        page.goto(url)
        page.get_by_text("عدد النتائج: 3").wait_for()
        shot("filters")
        cards = page.locator('[class*="st-key-details_"] button')
        bounds = cards.evaluate_all("els=>els.map(e=>[e.getBoundingClientRect().x,e.getBoundingClientRect().y,e.offsetWidth,e.offsetHeight])")
        print(bounds, flush=True)
        assert len(bounds)==3 and bounds[0][0]>bounds[1][0]>bounds[2][0]
        assert len({b[1] for b in bounds})==1 and min(b[3] for b in bounds)>=44
        assert cards.first.evaluate("e=>getComputedStyle(e).direction")=="rtl"
        cards.first.evaluate("e=>e.scrollIntoView({block:'center'})")
        shot("cards")
        cards.first.tap()
        page.get_by_text("استفسر عن العقار").wait_for()
        shot("detail")
        page.get_by_text("عرض جميع العقارات").tap()
        search = page.get_by_label("بحث بالكلمات")
        search.fill("البحر")
        search.press("Enter")
        page.get_by_text("عدد النتائج: 1").wait_for()
        shot("query")
        page.get_by_role("combobox").first.tap()
        page.get_by_role("option",name="فيلا").tap()
        shot("search")
        assert cards.count()==1 and "فيلا" in cards.first.inner_text()
        if os.getenv("CHECK_FILTERS") == "1":
            def choose(name, option):
                box = page.get_by_role("combobox",name=name,exact=True)
                box.evaluate("e=>e.scrollIntoView({block:'center'})")
                box.tap()
                box.fill(option)
                page.get_by_role("option",name=option,exact=True).tap()

            def enter(name, value):
                field = page.get_by_label(name,exact=True)
                field.fill(str(value))
                field.press("Enter")

            assert page.get_by_label("أقل سعر بالدينار",exact=True).is_disabled()
            choose("المنطقة","الشاطئ")
            choose("العملية","بيع")
            enter("أقل سعر بالدينار",185000)
            enter("أعلى سعر بالدينار",185000)
            enter("أقل مساحة بالمتر المربع",120)
            enter("أعلى مساحة بالمتر المربع",119)
            page.get_by_text("الحد الأدنى يجب",exact=False).wait_for()
            enter("أعلى مساحة بالمتر المربع",120)
            page.get_by_text("عدد النتائج: 1").wait_for()
            shot("inclusive")
            choose("العملية","إيجار")
            page.get_by_text("عدد النتائج: 0").wait_for()
            assert page.get_by_label("أعلى سعر بالدينار",exact=True).input_value()=="0"
            shot("rent")
            page.close()
            continue
        page.goto(url+"?manager=1")
        text = page.get_by_text
        text("موافقة ونشر").wait_for()
        text("موافقة ونشر").evaluate("e=>e.scrollIntoView({block:'center'})")
        shot("manager")
        page.get_by_label("التقييم الداخلي بالدينار").fill("876543")
        text("حفظ التقييم الخاص").tap()
        text("اختيار إظهار القيمة المحفوظة", exact=False).tap()
        text("التقييم المقرر عرضه بعد الاعتماد · 876,543", exact=False).wait_for()
        shot("valuation")
        text("موافقة ونشر").tap()
        text("تم اعتماد الإعلان للموقع.").wait_for()
        text("سحب إعلان منشور لإعادة المراجعة").tap()
        withdraw = page.get_by_role("button",name="سحب #1")
        withdraw.evaluate("e=>e.scrollIntoView({block:'center'})")
        shot("withdraw")
        withdraw.tap()
        text("التقييم المقرر عرضه بعد الاعتماد · مخفي").wait_for()
        text("موافقة ونشر").wait_for()
        page.get_by_role("tab",name="وارد واتساب").tap()
        text("اختيار مصادر المسودة",exact=False).tap()
        for ident in ("00000001","00000002"):
            combo=page.locator('[data-testid="stMultiSelect"]').get_by_role("combobox").first
            combo.evaluate("e=>e.scrollIntoView({block:'center'})")
            page.wait_for_timeout(400)
            combo.tap()
            page.get_by_role("option").filter(has_text=ident).tap()
            page.keyboard.press("Escape")
        text("أؤكد أن هذه الرسائل",exact=False).tap()
        text("المعاملة المقترحة",exact=False).evaluate("e=>e.scrollIntoView({block:'center'})")
        text("مسودة واحدة من 2",exact=False).wait_for()
        shot("preview")
        page.close()
