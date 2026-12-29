"""Only the adapter for GitHub names it in a text: a project can use another git
host."""

import ast
from pathlib import Path

import commiteam.orchestrator

# The exact text string, and why it must name GitHub.
ALLOWED: dict[str, str] = {}


def host_strings(source: str) -> list[str]:
    """The text strings of a module that name GitHub. Docstrings do not count."""
    nodes = list(ast.walk(ast.parse(source)))
    documented = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    docstrings = {
        id(node.body[0].value)
        for node in nodes
        if isinstance(node, documented)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    return [
        node.value
        for node in nodes
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "GitHub" in node.value
        and id(node) not in docstrings
    ]


def test_only_the_adapter_names_github() -> None:
    package = Path(commiteam.orchestrator.__file__).parent
    modules = [p for p in package.rglob("*.py") if p != package / "github.py"]
    # An empty search must not pass.
    assert package / "machine.py" in modules

    found = [
        (str(module.relative_to(package)), text)
        for module in modules
        for text in host_strings(module.read_text(encoding="utf-8"))
        if text not in ALLOWED
    ]

    assert found == []


def test_text_strings_that_name_github_are_found() -> None:
    source = '''
x = "plain GitHub"
y = f"formatted {x} on GitHub"
z = "joined " "GitHub"


def f() -> None:
    """Docstring."""
    "after GitHub"
'''
    assert sorted(host_strings(source)) == [
        " on GitHub",
        "after GitHub",
        "joined GitHub",
        "plain GitHub",
    ]


def test_docstrings_and_names_in_the_code_are_not_found() -> None:
    source = '''"""GitHub."""
from commiteam.orchestrator.github import GitHub


class GitHubLike(GitHub):
    """GitHub."""

    # GitHub.
    def f(self) -> str:
        """GitHub."""
        return "github"


async def g() -> None:
    """GitHub."""
'''
    assert host_strings(source) == []
