from dataclasses import asdict
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from test_whatsapp_inbox import CONFIG, message, payload, signature
from whatsapp_inbox import receive_webhook
from whatsapp_suggestions import suggest


class SuggestionTests(TestCase):
    def test_signed_synthetic_sources(self):
        raw = payload(message(text={"body": "أرض في العقبة المنطقة الخامسة، هاتف 0791234567"}),
                      message("image", 2, image={"id": "102", "caption": "المساحة ١٫٥ دونم"}),
                      message("audio", 3))
        queue = []
        self.assertEqual(receive_webhook(raw, signature(raw), CONFIG, queue.extend).status, 200)
        text, image, audio = queue
        fake_speech = Mock(return_value="السعر ٧٥٬٠٠٠ دينار أردني")
        result = suggest(text=text.text, caption=image.text, transcript=fake_speech(audio.media_id))
        self.assertEqual((result.price_jod, result.area_sqm), (75000, 1500))
        self.assertEqual((result.neighborhood, result.property_type), ("المنطقة الخامسة", "land"))
        self.assertFalse(result.missing or result.conflicts or result.ambiguous)
        self.assertNotIn("0791234567", str(asdict(result)))
        self.assertNotIn(text.sender_id, str(asdict(result)))

    def test_equivalent_replays(self):
        text = "شقة في الكرامة 120 m²، 45,000 JOD"
        item = suggest(text=text)
        self.assertEqual(item, suggest(text=text, caption=text, transcript="٤٥ ألف دينار ١٢٠ م²"))
        self.assertEqual((item.property_type, item.area_sqm, item.price_jod), ("apartment", 120, 45000))

    def test_conflicts_preserved_without_guessing(self):
        a = "محل تجاري في الكرامة 50 متر مربع 30000 JOD"
        b = "أرض في المحدود 2 دونم 50000 دينار"
        result = suggest(text=a, transcript=b)
        self.assertEqual(result, suggest(caption=b, transcript=a))
        self.assertEqual(set(result.conflicts), {"neighborhood", "property_type", "price_jod", "area_sqm"})
        for key in result.conflicts:
            self.assertIsNone(getattr(result, key))

    def test_no_defaults_or_raw_fields(self):
        result = suggest(text="العقبة، السعر 50000، اتصل ٠٧٩١٢٣٤٥٦٧، المالك فلان، بناية ٧")
        self.assertEqual(len(result.missing), 4)
        self.assertEqual(set(asdict(result)), set(result.missing) | {"ambiguous", "conflicts", "missing"})
        self.assertEqual(result, suggest())

    def test_price_uncertainty(self):
        for value in ("50-60 ألف دينار", "٣٠ إلى ٤٠ دينار", "0 JOD", "10,00 JOD",
                      "15.000 دينار", "-400 دينار", "سعر المتر 50 دينار", "40 JOD/m²",
                      "0791234567 دينار", "+962791234567 JOD", "حوالي 4000 JOD", "500 دينار كويتي"):
            with self.subTest(value=value):
                result = suggest(text=value)
                self.assertIsNone(result.price_jod)
                self.assertIn("price_jod", result.ambiguous)

    def test_uncertain_area_and_location(self):
        result = suggest(caption="قرب الكرامة بين 100 و 150 م²")
        self.assertIsNone(result.neighborhood)
        self.assertIsNone(result.area_sqm)
        self.assertEqual(set(result.ambiguous), {"area_sqm", "neighborhood"})

    def test_decimal_and_compound_area_name(self):
        result = suggest(transcript="محل تجاري في أم ملقان الغربية ٤٢٫٥ متر مربع")
        self.assertEqual(result.neighborhood, "أم ملقان الغربية")
        self.assertEqual(result.property_type, "shop")
        self.assertEqual(result.area_sqm, Decimal("42.5"))

    def test_adjacent_units_and_uncertain_second_source(self):
        item = suggest(text="120 م² 45000 JOD")
        self.assertEqual((item.area_sqm, item.price_jod), (120, 45000))
        for extra in ("نحو ٤٠٠٠٠ دينار", "سعر المتر المربع 400 دينار", "40000 دينار - 50000"):
            with self.subTest(extra=extra):
                result = suggest(text="45000 JOD", caption=extra)
                self.assertIsNone(result.price_jod)
                self.assertIn("price_jod", result.ambiguous)
