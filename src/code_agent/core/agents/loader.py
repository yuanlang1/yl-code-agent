import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class AgentProfile:
    name: str
    description: str
    system_prompt: str
    allowed_tools: list[str] = field(default_factory=list)
    model: str = ""


class AgentProfileLoader:
    _BUILTIN_DIR = Path(__file__).parent / "builtin"

    def load(self, name: str, workspace_root: Path | None = None) -> AgentProfile | None:
        for path in self._search_paths(name, workspace_root):
            if path.exists():
                try:
                    return self._parse(path, name)
                except Exception:
                    return None

        return None

    def _search_paths(self, name: str, workspace_root: Path | None = None) -> list[Path]:
        paths: list[Path] = []
        if workspace_root is not None:
            paths.append(workspace_root.resolve() / ".agent" / "agents" / f"{name}.toml")
        paths.append(Path.home() / ".agent" / "agents" / f"{name}.toml")
        paths.append(self._BUILTIN_DIR / f"{name}.toml")

        return paths

    def _parse(self, path: Path, name: str) -> AgentProfile:
        with open(path, "rb") as f:
            data = tomllib.load(f)

        agent = data.get("agent", {})
        return AgentProfile(
            name=name,
            description=agent.get("description", ""),
            system_prompt=agent.get("system_prompt", "").strip(),
            allowed_tools=agent.get("allowed_tools", []),
            model=agent.get("model", ""),
        )
