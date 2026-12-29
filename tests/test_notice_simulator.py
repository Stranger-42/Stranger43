from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from scripts.notice_simulator import FakeProvider, Simulation


class SimulationTests(TestCase):
    def test_only_scripted_provider(self):
        with self.assertRaises(TypeError):
            Simulation(Mock(), Mock())

    def test_lost_ack_restart_uses_only_receipt(self):
        token = str(uuid4())
        provider = FakeProvider()
        step = Mock(side_effect=[{"state":"started"}, {"state":"unknown","attempt":token},
                                 {"state":"simulated_success"}])
        self.assertEqual(Simulation(step,provider).run(token,"lost_ack"),"unknown")
        self.assertEqual(Simulation(step,provider).recover(),"simulated_success")
        self.assertEqual(provider.calls,[token])
        step.assert_called_with("simulated_success",token,provider.lookup(token))

    def test_no_evidence_does_not_trigger_retry(self):
        provider = FakeProvider()
        step = Mock(return_value={"state":"unknown","attempt":str(uuid4())})
        self.assertEqual(Simulation(step,provider).recover(),"unknown")
        self.assertEqual(provider.calls,[])
        step.assert_called_once_with("inspect")

    def test_no_start_no_invocation(self):
        provider = FakeProvider()
        for state in ("refused","ineligible","cancelled"):
            self.assertEqual(Simulation(Mock(return_value={"state":state}),provider).run(
                str(uuid4()),"accepted"),state)
        self.assertEqual(provider.calls,[])
