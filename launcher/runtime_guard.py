"""Startup import guard against leftover namespace directories after upgrades."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
import sys


DEFAULT_GUARDED_PACKAGES = ("pytz",)


class StaleNamespacePackageBlocker:
    """Reject implicit namespace-only directories left behind by older installs."""

    def __init__(
        self,
        packages: Iterable[str] = DEFAULT_GUARDED_PACKAGES,
        search_roots: Sequence[str | Path] | None = None,
    ) -> None:
        self.packages = frozenset(packages)
        self.search_roots = (
            tuple(Path(root).resolve() for root in search_roots)
            if search_roots is not None
            else None
        )

    def _matches_search_root(self, locations: Iterable[str]) -> bool:
        if self.search_roots is None:
            return True
        for location in locations:
            resolved = Path(location).resolve()
            if any(resolved == root or resolved.is_relative_to(root) for root in self.search_roots):
                return True
        return False

    def find_spec(self, fullname: str, path=None, target=None):
        top_level = fullname.split(".", 1)[0]
        if top_level not in self.packages:
            return None

        for finder in list(sys.meta_path):
            if finder is self or isinstance(finder, StaleNamespacePackageBlocker):
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is None:
                continue
            if spec.origin is not None:
                return None
            locations = spec.submodule_search_locations
            if locations is not None and self._matches_search_root(locations):
                raise ModuleNotFoundError(
                    f"Ignoring stale namespace directory for optional package '{fullname}'",
                    name=fullname,
                )
            return None
        return None


def install_stale_namespace_guard(
    packages: Iterable[str] = DEFAULT_GUARDED_PACKAGES,
    search_roots: Sequence[str | Path] | None = None,
) -> StaleNamespacePackageBlocker | None:
    """Install the namespace blocker in frozen builds (or explicit test roots)."""
    if search_roots is None:
        meipass = getattr(sys, "_MEIPASS", None)
        if not getattr(sys, "frozen", False) or not meipass:
            return None
        search_roots = (Path(meipass),)

    package_set = frozenset(packages)
    resolved_roots = tuple(Path(root).resolve() for root in search_roots)
    for finder in sys.meta_path:
        if (
            isinstance(finder, StaleNamespacePackageBlocker)
            and finder.packages == package_set
            and finder.search_roots == resolved_roots
        ):
            return finder

    blocker = StaleNamespacePackageBlocker(packages=package_set, search_roots=resolved_roots)
    sys.meta_path.insert(0, blocker)
    return blocker
