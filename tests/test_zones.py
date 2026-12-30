from typing import Any

import pytest

from commiteam.runner.zones import CLOSED, Guards, Zones, zones_text

ZONES = Zones(
    open=["src/**", "docs", "*.txt"],
    protected=["src/limits.py", "Makefile", "ci/*.yaml", "tools"],
    guards=Guards(paths=["src/sandbox"], host_tests="make escape"),
)


@pytest.mark.parametrize(
    ("path", "zone"),
    [
        ("src/a.py", "open"),
        ("src/a/.hidden", "open"),
        ("src/a\nb", "open"),
        ("docs/a/b.md", "open"),
        ("docs", "open"),
        ("a.txt", "open"),
        # An entry with a wildcard matches the full path.
        ("a/a.txt", "not listed"),
        ("docs2/a.md", "not listed"),
        # Open entries do not ignore the case.
        ("Docs/a.md", "not listed"),
        ("README.md", "not listed"),
        # The stricter zone wins.
        ("src/limits.py", "protected"),
        ("SRC/Limits.py", "protected"),
        ("src/sandbox/a/b.py", "protected"),
        ("src/Sandbox", "protected"),
        ("src/sandbox2.py", "open"),
        ("makefile", "protected"),
        ("tools/deep/x", "protected"),
        ("ci/a.YAML", "protected"),
        ("ci/a/b.yaml", "not listed"),
        ("AGENTS.md", "closed"),
        ("src/Claude.md", "closed"),
        ("src/sandbox/uv.lock", "closed"),
        ("docs/.GITHUB/a", "closed"),
        ("src/AGENTS.md.txt", "open"),
        # The agent CLIs load these too.
        ("src/.claude/settings.json", "closed"),
        ("src/.Claude/skills/a/SKILL.md", "closed"),
        (".codex/config.toml", "closed"),
        ("src/.agents/skills/a/SKILL.md", "closed"),
        ("src/CLAUDE.local.md", "closed"),
        ("AGENTS.override.md", "closed"),
        ("src/claude/a.py", "open"),
        # The CI of GitLab.
        ("src/.gitlab-ci.yml", "closed"),
        ("docs/.GITLAB/a", "closed"),
        ("src/.gitlab-ci.yml.example", "open"),
    ],
)
def test_zone_of_a_path(path: str, zone: str) -> None:
    assert ZONES.zone(path) == zone


@pytest.mark.parametrize(
    ("entry", "path", "matches"),
    [
        # The folder that a wildcard finds is protected with all its files.
        ("app/*/sandbox", "app/x/sandbox/a/b.py", True),
        ("app/*/sandbox", "app/x/sandbox", True),
        ("app/*/sandbox", "app/x/sandbox2/a.py", False),
        ("app/*", "app/x/a.py", True),
        ("app/?x", "app/ax/a.py", True),
        # Brackets are normal in the names of some web projects.
        ("app/[id]/page.tsx", "app/[id]/page.tsx", True),
        ("app/[id]/page.tsx", "app/[ID]/Page.tsx", True),
        ("app/[id]/page.tsx", "app/i/page.tsx", True),
        ("app/[id]/page.tsx", "app/x/page.tsx", False),
        ("app/[id]", "app/[id]/a/b.tsx", True),
        ("app/[...all]/*.tsx", "app/[...all]/a.tsx", True),
        ("app/[id]/**", "app/[id]/a.tsx", True),
        ("app/[[]id]", "app/[id]/a.tsx", True),
        # Each bracket can have its own meaning.
        ("app/[id]/v[0-9]", "app/[id]/v1/x.py", True),
        ("app/[id]/v[0-9]", "app/i/v[0-9]/x.py", True),
        ("app/[id]/v[0-9]", "app/[id]/vx/x.py", False),
        ("app/[[]id]/[slug].tsx", "app/[id]/[slug].tsx", True),
        ("app/[id]-v[0-9].py", "app/[id]-v1.py", True),
        ("app/[[0-9]]", "app/[5]/a.py", True),
        ("app/[[...all]]/a.py", "app/[[...all]]/a.py", True),
        ("app/" + "[a]" * 6, "app/[a]a[a]a[a]a/x.py", True),
    ],
)
def test_wildcard_protects_no_less_than_it_says(
    entry: str, path: str, matches: bool
) -> None:
    guards = Guards(paths=[entry], host_tests="make escape")
    protected = Zones(open=["app/**"], protected=[entry], guards=None)
    guarded = Zones(open=["app/**"], protected=[], guards=guards)
    for zones in (protected, guarded):
        assert zones.zone(path) == ("protected" if matches else "open")
    assert guarded.is_guard(path) == matches


def test_wildcard_opens_no_more_than_it_says() -> None:
    zones = Zones(open=["app/*/docs", "web/[id]/a.md"], protected=[], guards=None)
    assert zones.zone("app/x/docs") == zones.zone("web/i/a.md") == "open"
    for path in ("app/x/docs/a.md", "web/[id]/a.md"):
        assert zones.zone(path) == "not listed"


@pytest.mark.parametrize(
    "name", [".agents", ".claude", ".codex", "CLAUDE.local.md", "AGENTS.override.md"]
)
def test_configuration_cannot_name_a_rule_file_of_an_agent(name: str) -> None:
    with pytest.raises(ValueError, match="always closed"):
        Zones(open=[f"app/{name}"], protected=[], guards=None)


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        # Python reads this ** like *, so files in subfolders would stay open.
        ("app/**.py", "must be a whole part"),
        ("app/x**/a.py", "must be a whole part"),
        ("app/" + "[a]" * 7, "more than 6"),
    ],
)
def test_entry_that_can_protect_less_than_it_says_is_refused(
    entry: str, problem: str
) -> None:
    changes: list[dict[str, Any]] = [
        {"open": [entry]},
        {"protected": [entry]},
        {"guards": {"paths": [entry], "host_tests": "make escape"}},
    ]
    for change in changes:
        fields = {"open": [], "protected": [], "guards": None} | change
        with pytest.raises(ValueError, match=problem):
            Zones.model_validate(fields)


def test_guards_are_the_paths_that_limit_agents() -> None:
    assert ZONES.is_guard("SRC/sandbox/a.py")
    assert not ZONES.is_guard("Makefile")
    assert not ZONES.model_copy(update={"guards": None}).is_guard("src/sandbox/a.py")


@pytest.mark.parametrize("allow_protected", [False, True])
def test_text_names_every_zone(allow_protected: bool) -> None:
    text = zones_text(ZONES, allow_protected)
    protected = [*ZONES.protected, "src/sandbox"]
    parts = {
        "Open:": ZONES.open,
        "Protected, open in this task" if allow_protected else "": protected,
        "" if allow_protected else "Protected, closed in this task": protected,
        "Always closed, in any folder:": CLOSED,
    }
    for title, entries in parts.items():
        if title:
            _, _, rest = text.partition(f"\n\n{title}")
            listed = rest.split("\n\n")[0].splitlines()[1:]
            assert listed == [f"- {entry}" for entry in entries]
    assert ("the maintainer merges the PR" in text) == allow_protected
    assert "say so in your answer" in text


def test_a_protected_entry_cannot_open_the_ci_of_gitlab() -> None:
    zones = Zones(open=[], protected=["**"], guards=None)
    assert zones.zone(".gitlab-ci.yml") == "closed"


@pytest.mark.parametrize("allow_protected", [False, True])
def test_text_names_the_closed_files(allow_protected: bool) -> None:
    # Literal names: a name that leaves the list must not leave the test too.
    names = [
        *("AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "CLAUDE.local.md"),
        *(".agents", ".claude", ".codex", "uv.lock"),
        *(".github", ".gitlab", ".gitlab-ci.yml"),
    ]
    text = zones_text(ZONES, allow_protected)
    _, _, rest = text.partition("\n\nAlways closed, in any folder:\n")
    listed = rest.split("\n\n")[0].splitlines()
    assert sorted(listed) == sorted(f"- {name}" for name in names)


def test_text_of_empty_zones() -> None:
    text = zones_text(Zones(open=[], protected=[], guards=None), False)
    assert text.count("\n- none") == 2
