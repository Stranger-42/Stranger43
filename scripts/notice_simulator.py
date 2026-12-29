"""Offline provider and restartable simulation. No recipient data or I/O."""
from uuid import uuid4


class FakeProvider:
    def __init__(self):
        self.receipts = {}
        self.calls = []

    def simulate(self, attempt, outcome):
        self.calls.append(attempt)
        if outcome == "known_failure":
            return None
        if outcome == "timeout":
            raise TimeoutError
        if outcome not in ("accepted", "lost_ack"):
            raise ValueError("Unsupported fixture")
        receipt = str(uuid4())
        self.receipts[attempt] = receipt
        if outcome == "lost_ack":
            raise TimeoutError
        return receipt

    def lookup(self, attempt):
        return self.receipts.get(attempt)


class Simulation:
    def __init__(self, step, provider):
        if type(provider) is not FakeProvider:
            raise TypeError("Offline provider required")
        self.step, self.provider = step, provider

    def run(self, attempt, outcome):
        start = self.step("start", attempt)
        if start["state"] != "started":
            return start["state"]
        try:
            receipt = self.provider.simulate(attempt, outcome)
        except TimeoutError:
            return "unknown"
        state = "simulated_success" if receipt else "known_failure"
        return self.step(state, attempt, receipt)["state"]

    def recover(self):
        row = self.step("inspect")
        if row["state"] != "unknown":
            return row["state"]
        receipt = self.provider.lookup(row["attempt"])
        if receipt is None:
            return "unknown"
        return self.step("simulated_success", row["attempt"], receipt)["state"]
