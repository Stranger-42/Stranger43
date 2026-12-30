import unittest
from unittest.mock import patch

from whatsapp_auth_http import AuthRPC, _LOCAL


class AuthTests(unittest.TestCase):
    def make(self, origin=_LOCAL, key="sb_publishable_fixture"):
        return AuthRPC(origin, "11111111-1111-4111-8111-111111111111",
                       key, "test@example.com", "synthetic-canary")

    def test_closed(self):
        for origin in (_LOCAL + "/", "https://" + "a"*20 + ".supabase.co"):
            with self.assertRaises(ValueError):
                self.make(origin)
        with self.assertRaises(ValueError):
            self.make(key="sb_secret_fixture")

    @patch("whatsapp_auth_http.http.client.HTTPConnection")
    def test_no_replay_or_disclosure(self, conn):
        response = conn.return_value.getresponse.return_value
        response.length = 0
        rpc = self.make()
        for status, raw in [(401, b""), (302, b""), (200, b"1"*129),
                            (200, b"true"), (200, b"0"), (503, b"")]:
            conn.reset_mock()
            response.status = status
            response.read.return_value = raw
            rpc._session = ("synthetic-canary", "refresh", 9999999999)
            with self.assertRaises(RuntimeError) as error:
                rpc({"p_messages": [{}]})
            self.assertIsNone(error.exception.__context__)
            self.assertEqual(str(error.exception), "Intake unavailable")
            self.assertIsNone(rpc._session)
            self.assertEqual(conn.return_value.request.call_count, 1)
            conn.return_value.close.assert_called_once()
        conn.side_effect = OSError("synthetic-canary")
        with self.assertRaises(RuntimeError) as error:
            rpc({})
        self.assertIsNone(error.exception.__context__)
        self.assertNotIn("canary", str(error.exception))
