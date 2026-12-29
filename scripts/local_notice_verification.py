"""Only for the disposable local Auth/REST harness. No outbound messages."""
from hashlib import sha256
import hmac
import json
import secrets
import subprocess
from uuid import UUID, uuid4

from staging_smoke import require
from whatsapp_inbox import WebhookConfig, receive_webhook


class VerificationFixture:
    def __init__(self, container, accounts):
        require(container.startswith("supabase_db_aqaba-ci-"), "Disposable fixture required")
        self.container = container
        self.config = WebhookConfig("100", "200", secrets.token_hex(32), secrets.token_hex(32))
        self.senders = {}
        for role in ("ordinary", "inactive"):
            subject = str(UUID(accounts[role][2]))
            sender = "000" + str(secrets.randbits(80))
            self.senders[subject] = sender
            self._sql(f"""insert into private.notice_fixture_bindings values
                ('{subject}',{self._digest(sender)},'100','200');""")

    @staticmethod
    def _digest(text):
        return f"decode('{sha256(text.encode()).hexdigest()}','hex')"

    def _sql(self, statement):
        result = subprocess.run(["docker","exec","-i",self.container,"psql","-X","-qAt",
                                 "-U","postgres","-d","postgres","-v","ON_ERROR_STOP=1"],
                                input=statement, capture_output=True, text=True)
        require(result.returncode == 0, "Private fixture operation failed")
        return result.stdout.strip()

    def issue(self, subject):
        token = secrets.token_hex(32)
        issued = self._sql(f"""update private.notice_verifications
            set challenge_digest={self._digest(token)} where subject='{UUID(subject)}'
            and expires_at>clock_timestamp() and challenge_digest is null and verified_at is null
            returning true;""")
        require(issued == "t", "Missing pending challenge")
        return token

    def expire(self, subject):
        self._sql(f"""update private.notice_verifications set expires_at=clock_timestamp()-interval '1 second'
                      where subject='{UUID(subject)}';""")

    def inbound(self, subject, token, *, sender=None, account="100", phone="200", valid=True):
        event = {"type":"text","from":sender or self.senders[subject],"id":"wamid."+uuid4().hex,
                 "timestamp":"1798470000","text":{"body":token}}
        value = {"messaging_product":"whatsapp","metadata":{"phone_number_id":phone},"messages":[event]}
        raw = json.dumps({"object":"whatsapp_business_account","entry":[{"id":account,
            "changes":[{"field":"messages","value":value}]}]}).encode()
        signature = "sha256=" + hmac.new(self.config.app_secret.encode(),raw,sha256).hexdigest()
        verified = []
        def consume(batch):
            msg, = batch
            if msg.kind != "text":
                return
            # Account/phone were checked against the fixed config by receive_webhook.
            proof = self._sql(f"""select private.consume_notice_fixture('{UUID(subject)}',
                {self._digest(msg.sender_id)},'{self.config.account_id}','{self.config.phone_number_id}',
                {self._digest(msg.text)});""")
            if proof:
                verified.append(str(UUID(proof)))
        response = receive_webhook(raw, signature if valid else "", self.config, consume)
        require(response.status in (200,403), "Unexpected verification response")
        return verified[0] if verified else None

    def complete(self, api, subject):
        require(api.call("POST","/rest/v1/rpc/request_notice_verification",{"p_confirmed":True})
                == (200,"pending_verification"), "New explicit request required")
        proof = self.inbound(subject,self.issue(subject))
        require(bool(proof), "Synthetic verification failed")
        return proof
