from dataclasses import dataclass

@dataclass
class ContextBuilder:
    persona: str = "You are a disciplined US equities trading agent."

    def build(self, skill_hints: str = "", memory_tags: list[str] | None = None,
              memory_query: str = "", extra: str = "") -> str:
        parts = [self.persona]
        if skill_hints:  parts.append(skill_hints)
        if extra:        parts.append(extra)
        # memory_tags/query reserved for future hookup with persistent_memory
        return "\n\n".join(parts)
