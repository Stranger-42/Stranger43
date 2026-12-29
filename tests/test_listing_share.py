import unittest
from urllib.parse import parse_qs, urlsplit
from listing_share import listing_id, listing_url, public_share_text, whatsapp_share_url

ID = "12345678-1234-4234-9234-123456789abc"
BASE = "https://example.invalid/"
ROW = {"id": ID, "status": "approved", "title": "عقار تجريبي", "neighborhood": "العقبة",
       "price_jod": 12345, "property_type": "land", "transaction_type": "sale",
       "owner_contact_phone": "PRIVATE_PHONE", "address_private": "PRIVATE_ADDRESS",
       "admin_notes": "PRIVATE_NOTE", "internal_valuation": "PRIVATE_EVAL",
       "description": "PRIVATE_DESCRIPTION"}


class ListingShareTests(unittest.TestCase):
    def test_listing_id_validation(self):
        self.assertEqual(listing_id(ID), ID)
        for invalid in ("", "anything", "eq." + ID, [ID], None, ID + " "):
            self.assertIsNone(listing_id(invalid))

    def test_canonical_link(self):
        self.assertEqual(listing_url(BASE, ID), BASE + "?listing=" + ID)
        self.assertEqual(listing_url("https://example.invalid/path", ID),
                         "https://example.invalid/path?listing=" + ID)

    def test_invalid_base_rejected(self):
        for unsafe in ("", None, "http://example.invalid", "https://user:pass@example.invalid",
                       "https://example.invalid?x=1", "https://example.invalid/#fragment",
                       "javascript:alert(1)", "https://example.invalid:444", "https://"):
            with self.subTest(unsafe=unsafe):
                self.assertIsNone(listing_url(unsafe, ID))

    def test_pending_or_rejected_not_shared(self):
        for status in ("pending", "rejected", None):
            self.assertIsNone(public_share_text({**ROW, "status": status}, BASE))

    def test_share_text_has_no_private_fields(self):
        msg = public_share_text(ROW, BASE)
        self.assertIn("12,345 د.أ", msg)
        self.assertIn(BASE + "?listing=" + ID, msg)
        self.assertNotIn("PRIVATE_", msg)

    def test_villa_transaction_and_no_signed_images(self):
        from aqaba_catalog import PT
        self.assertEqual(set(PT.values()), {"land", "apartment", "shop", "villa"})
        for op, label in (("sale", "للبيع"), ("rent", "للإيجار")):
            msg = public_share_text({**ROW, "property_type":"villa", "transaction_type":op,
                                     "image_url":"https://private.invalid/object"}, BASE)
            self.assertIn("فيلا " + label, msg)
            for private in ("PRIVATE_", "شهر", "private.invalid"):
                self.assertNotIn(private, msg)

    def test_share_url_encodes_text(self):
        msg = public_share_text(ROW, BASE)
        url = urlsplit(whatsapp_share_url(msg))
        self.assertEqual(url.scheme, "https")
        self.assertEqual(url.netloc, "wa.me")
        self.assertEqual(parse_qs(url.query)["text"], [msg])

    def test_contact_number_is_explicitly_validated(self):
        self.assertIsNone(whatsapp_share_url("test", "+962123456789"))
        self.assertIsNone(whatsapp_share_url("test", "1?x=malicious"))
        self.assertEqual(urlsplit(whatsapp_share_url("test", "962700000000")).path, "/962700000000")
