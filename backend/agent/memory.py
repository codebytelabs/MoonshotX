from dataclasses import dataclass, field

@dataclass
class WorkspaceMemory:
    goal: str = ""
    notes: list[str] = field(default_factory=list)
    facts: dict[str, str] = field(default_factory=dict)

    def remember(self, key: str, value: str): self.facts[key] = value
    def note(self, text: str): self.notes.append(text)
