"""Generated fixtures only. No user files, network or storage credentials."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
from unittest import TestCase
from unittest.mock import Mock, patch
import zlib

from PIL import Image, PngImagePlugin

from test_whatsapp_inbox import CONFIG, message, payload, signature
from whatsapp_image import MAX_BYTES, InvalidImage, validate_image, _jpeg, _png
from whatsapp_inbox import receive_webhook
from whatsapp_media import OfflineWorker, Download
from whatsapp_store import APPROVED_TEXT_ROUTES


def sample(fmt, size=(32,24), **kwargs):
    buf = BytesIO()
    Image.new("RGB",size,"navy").save(buf,fmt,**kwargs)
    return buf.getvalue()


def chunk(kind, body):
    return (len(body).to_bytes(4,"big")+kind+body+
            zlib.crc32(kind+body).to_bytes(4,"big"))


class ImageTests(TestCase):
    def test_real_jpeg_png_private_worker(self):
        self.assertFalse(APPROVED_TEXT_ROUTES)
        with patch("socket.socket",side_effect=AssertionError("No network")) as network:
            for fmt,mime in (("JPEG","image/jpeg"),("PNG","image/png")):
                data = sample(fmt)
                before = sha256(data).hexdigest()
                self.assertEqual(self.process(data,mime),"saved")
                self.assertEqual(sha256(data).hexdigest(),before)
            network.assert_not_called()

    def process(self, data, mime):
        rows = []
        raw = payload(message("image"))
        self.assertEqual(receive_webhook(raw,signature(raw),CONFIG,rows.extend).status,200)
        def fetch(src):
            return Download(src,mime,len(data),sha256(data).hexdigest(),(data,))
        return OfflineWorker(CONFIG.account_id,CONFIG.phone_number_id,fetch).process(rows[0])

    def test_reject_invalid_and_mislabeled(self):
        jpeg, png = sample("JPEG"), sample("PNG")
        broken = png[:33] + chunk(b"IDAT",b"broken") + png[-12:]
        for data,mime in ((b"","image/png"),(bytes(MAX_BYTES+1),"image/png"),
                          (png[:-5],"image/png"),(png,"image/jpeg"),(jpeg,"image/png"),
                          (jpeg[:-4],"image/jpeg"),(jpeg[:50]+jpeg[-2:],"image/jpeg"),
                          (png+png,"image/png"),(jpeg+jpeg,"image/jpeg")):
            with self.assertRaises(InvalidImage):
                validate_image(data,mime)
        self.assertEqual(self.process(broken,"image/png"),"rejected")
        self.assertEqual(self.process(b"\xff\xd8\xffabc\xff\xd9","image/jpeg"),"rejected")

    def test_animation_dimensions_and_inflation(self):
        second = Image.new("RGB",(32,24),"gold")
        animation = sample("PNG",save_all=True,append_images=[second])
        png = sample("PNG")
        inflated = png[:33]+chunk(b"IDAT",zlib.compress(bytes(2_000_000)))+png[-12:]
        huge = png[:8]+chunk(b"IHDR",(4000).to_bytes(4,"big")*2+png[24:29])+png[33:]
        for data in (animation, inflated, huge, sample("PNG",(6001,1))):
            with self.assertRaises(InvalidImage):
                validate_image(data,"image/png")

    def test_strip_metadata_in_decode_copy_and_no_logs(self):
        marker = "synthetic-private-marker"
        exif = Image.Exif()
        exif[270] = marker
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment",marker)
        jpeg, png = sample("JPEG",exif=exif), sample("PNG",pnginfo=info)
        for original,clean in ((jpeg,_jpeg(jpeg)),(png,_png(png)[0])):
            self.assertIn(marker.encode(),original)
            self.assertNotIn(marker.encode(),clean)
        logs = StringIO()
        with redirect_stdout(logs), redirect_stderr(logs):
            validate_image(jpeg,"image/jpeg")
            validate_image(png,"image/png")
            with self.assertRaises(InvalidImage):
                validate_image(jpeg[:-2],"image/jpeg")
        self.assertEqual(logs.getvalue(),"")

    def test_timeout_and_no_upload(self):
        with patch("whatsapp_image.TIMEOUT",0), self.assertRaises(TimeoutError):
            validate_image(sample("JPEG"),"image/jpeg")
        from test_private_media_restart import JOB, SyntheticWorker
        api, upload = Mock(), Mock()
        api.call.side_effect = [(200,JOB),(200,{"status":"pending"})]
        broken = b"\xff\xd8\xffabc\xff\xd9"
        def fetch(src):
            return Download(src,"image/jpeg",len(broken),sha256(broken).hexdigest(),(broken,))
        self.assertEqual(SyntheticWorker(api,fetch,lambda key:None,upload).run("msg"),"pending")
        upload.assert_not_called()
        self.assertEqual(api.call.call_args.args[2]["p_action"],"fail")

    def test_pixel_only_review_copy(self):
        from whatsapp_image import review_copy
        exif = Image.Exif()
        exif[270] = "fixture-location"
        exif[34853] = {1:"N",2:(1,2,3),3:"E",4:(4,5,6)}
        info = PngImagePlugin.PngInfo()
        info.add_text("Location","fixture-location",zip=True)
        for fmt,mime in (("JPEG","image/jpeg"),("PNG","image/png")):
            raw = sample(fmt,exif=exif,pnginfo=info,icc_profile=b"test-profile")
            before = sha256(raw).digest()
            with Image.open(BytesIO(raw)) as original:
                self.assertIn(34853,original.getexif())
            result = review_copy(raw,mime)
            self.assertNotEqual(raw,result)
            self.assertEqual(before,sha256(raw).digest())
            with Image.open(BytesIO(result)) as image:
                image.load()
                self.assertEqual((image.format,image.size,image.mode),(fmt,(32,24),"RGB"))
                self.assertFalse(image.getexif())
                self.assertFalse(image.info)
                self.assertGreater(image.getpixel((0,0))[2],100)
            self.assertNotIn(b"fixture-location",result)
            self.assertNotIn(b"test-profile",result)

    def test_no_hidden_pixels_or_oversized_copy(self):
        from whatsapp_image import review_copy
        buf = BytesIO()
        Image.new("RGBA",(3,2),(250,0,0,0)).save(buf,"PNG")
        with Image.open(BytesIO(review_copy(buf.getvalue(),"image/png"))) as copy:
            self.assertEqual(copy.getpixel((0,0)),(255,255,255))
        with self.assertRaises(InvalidImage):
            review_copy(buf.getvalue()[:-2],"image/png")
        with patch("whatsapp_image.MAX_BYTES",len(buf.getvalue())), self.assertRaises(InvalidImage):
            # A tiny palette-free grayscale input expands when rendered RGB.
            tiny = BytesIO()
            Image.new("1",(64,64)).save(tiny,"PNG")
            self.assertLessEqual(len(tiny.getvalue()),len(buf.getvalue()))
            review_copy(tiny.getvalue(),"image/png")
