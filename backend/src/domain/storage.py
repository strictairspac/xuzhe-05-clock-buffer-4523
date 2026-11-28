from src.domain.inputs import Page


class SliceStore:
    """Keeps durable generations independently from buffer frames."""

    def __init__(self, pages: list[Page]):
        self.pages = {page.code: page for page in pages}
        self.durable = {page.code: page.generation for page in pages}
        self.io = []

    def load(self, code: str) -> int:
        generation = self.durable[code]
        self.io.append({
            "operation": "read",
            "code": code,
            "generation": generation,
            "cost_ms": self.pages[code].read_ms,
        })
        return generation

    def persist(self, code: str, generation: int, reason: str) -> None:
        self.durable[code] = generation
        self.io.append({
            "operation": "write",
            "code": code,
            "generation": generation,
            "reason": reason,
            "cost_ms": self.pages[code].write_ms,
        })

    def statement(self) -> dict:
        return {
            "durable_generations": dict(self.durable),
            "events": self.io,
            "reads": sum(entry["operation"] == "read" for entry in self.io),
            "writes": sum(entry["operation"] == "write" for entry in self.io),
            "cost_ms": sum(entry["cost_ms"] for entry in self.io),
        }

    def capture(self) -> dict:
        """Durable state needed to resume after a crash."""
        return {"durable": dict(self.durable), "io": [dict(entry) for entry in self.io]}

    @classmethod
    def restore(cls, pages: list[Page], saved: dict) -> "SliceStore":
        store = cls(pages)
        store.durable = dict(saved["durable"])
        store.io = [dict(entry) for entry in saved["io"]]
        return store
