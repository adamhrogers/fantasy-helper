"""Prompts and setups, shipped inside the package (M4 A4, ADR 0045).

Each prompt is a template file in this folder (`string.Template`, `$name` placeholders).
`manifest.toml` lists every version of every prompt, oldest first, with the sha256 of its file and
why it changed. A prompt whose file no longer matches its latest version is refused here, and a
test fails with the hash to add, so a prompt's text can't change without a new version.

Each file in `setups/` is one setup: it names roles, and the prompt each role's steps send. It
never names a model; `config.settings.role_model` maps a role to its model and effort.

`render` is the only way to make a `RenderedPrompt`, and a `BrainRequest` takes nothing else, so
whatever the brain sends is a manifest prompt, named by its setup and version.
"""

import hashlib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from string import Template

from fantasy_helper.config.settings import BRAIN_ROLES

MANIFEST = "manifest.toml"
SETUPS = "setups"
_MINTED = object()  # only `render` holds this, so only `render` makes a RenderedPrompt


class PromptCatalogError(Exception):
    """The packaged prompts, manifest and setups don't agree, or a render asked for something
    that isn't there."""


@dataclass(frozen=True)
class PromptVersion:
    version: int
    sha256: str
    why: str


@dataclass(frozen=True)
class Prompt:
    name: str
    template: str
    versions: tuple[PromptVersion, ...]  # oldest first; the last is the file's

    @property
    def version(self) -> int:
        return self.versions[-1].version

    @property
    def sha256(self) -> str:
        return self.versions[-1].sha256

    @property
    def label(self) -> str:
        return f"{self.name}-{self.version}"

    @property
    def placeholders(self) -> frozenset[str]:
        return frozenset(Template(self.template).get_identifiers())


@dataclass(frozen=True)
class Setup:
    name: str
    about: str
    roles: Mapping[str, Mapping[str, str]]  # role -> step -> prompt name


@dataclass(frozen=True)
class Catalog:
    prompts: Mapping[str, Prompt]
    setups: Mapping[str, Setup]

    def prompt_for(self, setup: str, role: str, step: str) -> Prompt:
        found = self.setups.get(setup)
        if found is None:
            raise PromptCatalogError(f"no setup named {setup!r}")
        name = found.roles.get(role, {}).get(step)
        if name is None:
            raise PromptCatalogError(f"setup {setup!r} has no prompt for {role}.{step}")
        return self.prompts[name]


@dataclass(frozen=True)
class RenderedPrompt:
    """A manifest prompt filled in for one request. Made only by `render`."""

    text: str
    setup: str
    role: str
    name: str
    version: int
    _minted: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._minted is not _MINTED:
            raise TypeError("a RenderedPrompt is made only by render()")

    @property
    def label(self) -> str:
        """What traces and output show as the prompt, e.g. `writer-draft-2`."""
        return f"{self.name}-{self.version}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _folder() -> Traversable:
    return files(__name__)


def _versions(name: str, entries: object) -> tuple[PromptVersion, ...]:
    if not isinstance(entries, list) or not entries:
        raise PromptCatalogError(f"{MANIFEST}: {name} needs at least one [[{name}]] entry")
    versions: list[PromptVersion] = []
    for n, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or set(entry) != {"version", "sha256", "why"}:
            raise PromptCatalogError(
                f"{MANIFEST}: each [[{name}]] entry has exactly version, sha256 and why"
            )
        version, digest, why = entry["version"], entry["sha256"], entry["why"]
        if version != n:
            raise PromptCatalogError(
                f"{MANIFEST}: {name}'s versions must run 1, 2, 3... in order; entry {n} says "
                f"{version!r}"
            )
        if not isinstance(digest, str) or not isinstance(why, str) or not why.strip():
            raise PromptCatalogError(f"{MANIFEST}: {name} {n} needs a sha256 and a why")
        versions.append(PromptVersion(version=n, sha256=digest, why=why))
    if len({v.sha256 for v in versions}) != len(versions):
        raise PromptCatalogError(f"{MANIFEST}: two versions of {name} have the same hash")
    return tuple(versions)


def _prompt(folder: Traversable, name: str, entries: object) -> Prompt:
    versions = _versions(name, entries)
    raw = folder.joinpath(f"{name}.txt").read_bytes()
    actual, latest = sha256(raw), versions[-1]
    if actual != latest.sha256:
        raise PromptCatalogError(
            f"{name}.txt changed, but {MANIFEST} still ends at version {latest.version} with a "
            f"different hash. A prompt's text never changes without a new version: add\n\n"
            f'[[{name}]]\nversion = {latest.version + 1}\nsha256 = "{actual}"\n'
            f'why = "<what changed and why>"\n\n'
            f"below its last entry, and leave the earlier entries as they are. (Still working on "
            f"an unmerged version? Then update that entry's sha256 instead.)"
        )
    template = raw.decode("utf-8")
    if not Template(template).is_valid():
        raise PromptCatalogError(f"{name}.txt has a `$` that isn't a $placeholder (write $$)")
    return Prompt(name=name, template=template, versions=versions)


def _setup(name: str, data: dict[str, object], prompts: Mapping[str, Prompt]) -> Setup:
    about, roles = data.get("about"), data.get("roles")
    if set(data) != {"about", "roles"} or not isinstance(about, str) or not isinstance(roles, dict):
        raise PromptCatalogError(f"setup {name}: needs exactly `about` and [roles.<role>] tables")
    parsed: dict[str, dict[str, str]] = {}
    for role, steps in roles.items():
        if role not in BRAIN_ROLES:
            raise PromptCatalogError(
                f"setup {name}: {role!r} is not a role in config.settings.BRAIN_ROLES"
            )
        if not isinstance(steps, dict) or not steps:
            raise PromptCatalogError(f"setup {name}: [roles.{role}] maps steps to prompts")
        for step, prompt in steps.items():
            if prompt not in prompts:
                raise PromptCatalogError(f"setup {name}: {role}.{step} names no prompt: {prompt}")
        parsed[role] = dict(steps)
    return Setup(name=name, about=about, roles=parsed)


def load(folder: Traversable) -> Catalog:
    """Read and check every prompt, the manifest and every setup in `folder`. Raises
    `PromptCatalogError` on the first thing that doesn't agree."""
    manifest = tomllib.loads(folder.joinpath(MANIFEST).read_text(encoding="utf-8"))
    files_ = {f.name.removesuffix(".txt") for f in folder.iterdir() if f.name.endswith(".txt")}
    if files_ != set(manifest):
        raise PromptCatalogError(
            f"every prompt file needs entries in {MANIFEST} and every entry a file; "
            f"files without entries: {sorted(files_ - set(manifest))}, "
            f"entries without files: {sorted(set(manifest) - files_)}"
        )
    prompts = {name: _prompt(folder, name, manifest[name]) for name in sorted(manifest)}
    setups: dict[str, Setup] = {}
    for f in sorted(folder.joinpath(SETUPS).iterdir(), key=lambda f: f.name):
        if f.name.endswith(".toml"):
            name = f.name.removesuffix(".toml")
            setups[name] = _setup(name, tomllib.loads(f.read_text(encoding="utf-8")), prompts)
    used = {p for s in setups.values() for steps in s.roles.values() for p in steps.values()}
    if unused := sorted(set(prompts) - used):
        raise PromptCatalogError(f"prompts no setup uses: {unused}")
    return Catalog(prompts=prompts, setups=setups)


@cache
def catalog() -> Catalog:
    """The packaged prompts and setups, read and checked once."""
    return load(_folder())


def render(setup: str, role: str, step: str, **values: str) -> RenderedPrompt:
    """The prompt `setup` names for `role`'s `step`, filled in. Every placeholder must be given,
    and nothing else."""
    prompt = catalog().prompt_for(setup, role, step)
    if set(values) != prompt.placeholders:
        raise PromptCatalogError(
            f"{prompt.label} takes {sorted(prompt.placeholders)}, not {sorted(values)}"
        )
    text = Template(prompt.template).substitute(values)
    return RenderedPrompt(
        text=text,
        setup=setup,
        role=role,
        name=prompt.name,
        version=prompt.version,
        _minted=_MINTED,
    )
