import unittest
from unittest.mock import MagicMock
from types import SimpleNamespace

from public_search import catalog


class PublicSearchTests(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id="1",status="approved",published_at="fixture",title="فيلا",
                          property_type="villa",transaction_type="sale",neighborhood="الشاطئ",
                          area_sqm=120,price_jod=100,admin_notes="private",disclosed_value_jod=789)]
        self.sb = MagicMock()
        q = self.sb.table.return_value
        q.select.return_value=q.eq.return_value=q.order.return_value=q.not_.is_.return_value=q
        q.gte.return_value=q.lte.return_value=q
        q.range.side_effect=lambda a,b: SimpleNamespace(execute=lambda: SimpleNamespace(data=self.rows[a:b+1]))

    def test_limits_and_operation(self):
        self.assertEqual(len(catalog(self.sb,operation="sale",kind="villa",district="الشاطئ",
                                     price=(100,100),size=(120,120))),1)
        for params in (dict(operation="rent"),dict(district="البلد"),dict(size=(121,0)),
                       dict(operation="sale",price=(0,99)),dict(kind="shop")):
            self.assertFalse(catalog(self.sb,**params))
        self.rows[0]["area_sqm"]=None
        self.assertFalse(catalog(self.sb,size=(0,120)))
        for params in (dict(price=(1,0)),dict(size=(100,99))):
            with self.assertRaises(ValueError):
                catalog(self.sb,**params)

    def test_private_and_withdrawn(self):
        for word in ("private","789"):
            self.assertFalse(catalog(self.sb,words=word))
        self.assertNotIn("admin_notes",catalog(self.sb,listing="1")[0])
        self.rows[0]["status"]="pending"
        self.assertFalse(catalog(self.sb,listing="1"))
        self.rows[0].update(status="approved",published_at=None)
        self.assertFalse(catalog(self.sb))

    def test_older_match(self):
        self.rows[:0]=[dict(self.rows[0],id=str(i+2),title="آخر") for i in range(200)]
        self.assertEqual(catalog(self.sb,words="فيلا")[0]["id"],"1")
