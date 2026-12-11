"""Filesystem-only path conversion for monthly Shopee artifacts.

Keep ordinary paths for containment checks and persisted metadata. Convert only
at the I/O boundary so deep Windows export folders do not depend on the host's
LongPathsEnabled registry setting.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
import hashlib
from pathlib import Path
import tempfile


def io_path(path: str | os.PathLike[str]) -> Path:
    """Return an absolute extended Windows path, or an unchanged POSIX Path."""
    value = Path(path)
    if os.name != "nt":
        return value
    raw = os.path.abspath(os.fspath(value))
    if raw.startswith("\\\\?\\"):
        return Path(raw)
    if raw.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + raw[2:])
    return Path("\\\\?\\" + raw)


def _file_digest(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with io_path(path).open("rb") as stream:
        while chunk := stream.read(65536):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


_OWNED_STAGE_TOKEN = object()


class DownloadWorkspace:
    """Own one browser download directory and its verified archive copies."""

    def __init__(self, target: Path, download_path: Path, *, _owner_token=None) -> None:
        self.target = target
        self.download_path = download_path
        self.staged = download_path != target
        self._owned = _owner_token is _OWNED_STAGE_TOKEN
        stage_stat = io_path(download_path).stat(follow_symlinks=False) if self.staged and self._owned else None
        self._stage_identity = (stage_stat.st_dev, stage_stat.st_ino) if stage_stat else None
        self._archived: dict[Path, tuple[Path, tuple[int, str]]] = {}

    def archive_file(self, source: Path) -> Path:
        try:
            return self._archive_file(source)
        except OSError as exc:
            raise ValueError(f"下载原件归档失败（{type(exc).__name__}），暂存原件已保留") from exc

    def _archive_file(self, source: Path) -> Path:
        source = Path(source).resolve()
        if source.parent != self.download_path or io_path(source).is_symlink():
            raise ValueError("下载原件不在本次独立下载目录内")
        if not self.staged:
            return source
        if source in self._archived:
            raise ValueError("同一下载原件不能重复归档")
        destination = self.target / source.name
        expected = _file_digest(source)
        # Exclusive creation prevents overwriting an earlier original even if
        # another actor writes into the previously empty target directory.
        with io_path(source).open("rb") as incoming, io_path(destination).open("xb") as outgoing:
            while chunk := incoming.read(65536):
                outgoing.write(chunk)
        if _file_digest(destination) != expected or _file_digest(source) != expected:
            raise ValueError("下载原件归档后的大小或 SHA-256 不一致，暂存原件已保留")
        self._archived[source] = (destination, expected)
        return destination

    def finish(self) -> None:
        if not self.staged:
            return
        if not self._owned:
            raise ValueError("暂存目录并非本次创建，已拒绝清理")
        stage_stat = io_path(self.download_path).stat(follow_symlinks=False)
        if (io_path(self.download_path).is_symlink() or self.download_path.resolve(strict=True) != self.download_path
                or (stage_stat.st_dev, stage_stat.st_ino) != self._stage_identity):
            raise ValueError("本次下载暂存目录身份已变化，已拒绝清理")
        children = {self.download_path / child.name for child in io_path(self.download_path).iterdir()}
        if not self._archived or children != set(self._archived):
            raise ValueError("下载暂存目录存在未归档文件，已保留以防遗漏")
        # Confirm every destination before deleting any temporary original.
        for source, (destination, expected) in self._archived.items():
            if io_path(source).is_symlink() or source.resolve(strict=True).parent != self.download_path:
                raise ValueError("下载暂存原件路径已变化，已拒绝清理")
            if _file_digest(source) != expected or _file_digest(destination) != expected:
                raise ValueError("清理暂存前原件与归档复核不一致，暂存原件已保留")
        for source in self._archived:
            io_path(source).unlink()
        # Never recursively delete a shared directory or unexpected new files.
        io_path(self.download_path).rmdir()


@contextmanager
def download_workspace(directory: str | Path):
    """Stage deep Windows browser downloads in an owned ordinary short path.

    Chromium does not reliably accept the extended namespace used by Python
    file I/O. Reserve room for observed source filenames and .crdownload names.
    """
    target = Path(directory).resolve()
    io_path(target).mkdir(parents=True, exist_ok=True)
    if any(io_path(target).iterdir()):
        raise ValueError("本次下载目录非空，已拒绝混用旧文件")
    staged = os.name == "nt" and len(str(target)) > 160
    download_path = Path(tempfile.mkdtemp(prefix="hqyl-s-")) if staged else target
    workspace = DownloadWorkspace(target, download_path.resolve(), _owner_token=_OWNED_STAGE_TOKEN if staged else None)
    try:
        if str(workspace.download_path).startswith("\\\\?\\") or (staged and len(str(download_path)) > 160):
            raise ValueError("用户临时目录过长，无法建立浏览器短路径下载暂存")
        yield workspace
        workspace.finish()
    except Exception as exc:
        if staged:
            message = f"{exc}；下载暂存保留于：{workspace.download_path}"
            if isinstance(exc, OSError):
                raise ValueError(message) from exc
            # Preserve browser authentication/dispatch exception types and
            # attributes while making the retained local location visible.
            exc.args = (message,)
        raise
