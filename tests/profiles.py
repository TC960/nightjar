"""Run a test against another applicant than profile.example/.

profile.example/ is a plain U.S.-citizen new grad applying in the US only.
A test that needs a different situation switches to a small fixture under
tests/fixtures/profiles/<name>/. Each fixture holds only the files that
differ (answers.yml, search.yml, candidate_profile.md); everything else
(skills pool, free-text answers, resumes/README) comes from the example.

  intl_student          F-1 student in the US, US only. Needs no sponsorship to
                        start (expects OPT, does not hold it yet), needs H-1B
                        sponsorship later.
  two_countries         U.S. citizen who also applies for new-grad roles in the
                        UK, where they hold no right to work and would need a
                        sponsored visa. Currently employed (part-time).
  two_graduation_dates  U.S. permanent resident whose full-time applications
                        state the earliest graduation (December 2027) and
                        internship ones the planned one (May 2028, still
                        enrolled), each with its own resume.

Use it as a class decorator, a method decorator or a context manager:

    @use_profile("intl_student")
    class TestSponsorshipScreen(unittest.TestCase): ...

    with use_profile("two_countries"):
        ...

    with use_profile("example", answers={"preferences.current_company": "Acme Labs"}):
        ...                                   # one value changed, in a temp copy

It points PROFILE_DIR at a temporary copy and calls jobbot.profile.reload();
every profile read in jobbot/ happens at call time (nothing derives a module
constant from the profile at import), so that is all a switch needs. Both are
restored afterwards. A class decorator switches in setUpClass and restores in
a class cleanup, so setUp and every test of the class see the fixture.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

import yaml

from jobbot import profile

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "profiles"


def fixture_names() -> list[str]:
    return sorted(p.name for p in FIXTURES.iterdir() if (p / "answers.yml").exists())


def _set(data: dict, dotted: str, value) -> None:
    node = data
    *parents, last = dotted.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value


def _apply(path: Path, overrides: dict | None) -> None:
    if not overrides:
        return
    data = yaml.safe_load(path.read_text()) or {}
    for dotted, value in overrides.items():
        _set(data, dotted, value)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@contextlib.contextmanager
def _pointed_at(path: Path):
    old = os.environ.get("PROFILE_DIR")
    os.environ["PROFILE_DIR"] = str(path)
    profile.reload()
    try:
        yield path
    finally:
        if old is None:
            os.environ.pop("PROFILE_DIR", None)
        else:
            os.environ["PROFILE_DIR"] = old
        profile.reload()


@contextlib.contextmanager
def profile_copy(name: str = "example", answers: dict | None = None, search: dict | None = None):
    """A temporary profile: profile.example/, the fixture's files on top, then
    `answers` / `search` overrides ({"dotted.key": value}). Yields its path."""
    if name != "example" and not (FIXTURES / name / "answers.yml").exists():
        raise LookupError(f"no fixture profile {name!r}; have {fixture_names()}")
    tmp = Path(tempfile.mkdtemp(prefix=f"profile-{name}-"))
    try:
        shutil.copytree(profile.EXAMPLE_DIR, tmp, dirs_exist_ok=True)
        if name != "example":
            shutil.copytree(FIXTURES / name, tmp, dirs_exist_ok=True)
        _apply(tmp / "answers.yml", answers)
        _apply(tmp / "search.yml", search)
        with _pointed_at(tmp):
            yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class use_profile(contextlib.ContextDecorator):
    """Switch the profile for a block, a test method or a whole TestCase class."""

    def __init__(self, name: str = "example", answers: dict | None = None, search: dict | None = None):
        if name != "example" and not (FIXTURES / name / "answers.yml").exists():
            raise LookupError(f"no fixture profile {name!r}; have {fixture_names()}")
        self.name, self.answers, self.search = name, answers, search
        self._open: list[contextlib.ExitStack] = []

    def _cm(self):
        return profile_copy(self.name, self.answers, self.search)

    def __enter__(self) -> Path:
        stack = contextlib.ExitStack()
        path = stack.enter_context(self._cm())
        self._open.append(stack)
        return path

    def __exit__(self, *exc) -> bool:
        self._open.pop().close()
        return False

    def __call__(self, obj):
        if isinstance(obj, type):
            return self._decorate_class(obj)
        return super().__call__(obj)

    def _decorate_class(self, cls: type) -> type:
        original = cls.setUpClass
        switch = self

        def setUpClass(klass):
            stack = contextlib.ExitStack()
            stack.enter_context(switch._cm())
            klass.addClassCleanup(stack.close)
            original.__func__(klass)

        cls.setUpClass = classmethod(setUpClass)
        cls.profile_fixture = self.name
        return cls
