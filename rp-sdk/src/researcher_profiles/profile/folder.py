"""``ProfileFolder``: the one class that opens profile files on disk.

A path that came from data (a manifest, an index file, an archive member, a
database row, another server's answer) reaches the disk only through here, and
a folder that holds data from outside is filled only through here.
"""

import errno
import os
import re
import stat
import uuid
from pathlib import Path

from ..schema import ProfilePath

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR = getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | _CLOEXEC
# O_NONBLOCK, so that opening a pipe returns instead of waiting.
_FILE = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | _CLOEXEC

#: The folder holds no such regular file: absent, a link, a folder or a device.
_GONE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENXIO, errno.EISDIR})

#: What an interrupted :meth:`ProfileFolder.write` can leave behind.
_LEFTOVER = re.compile(r"\.[0-9a-f]{32}\.tmp")

#: The largest file a profile may hold.
MAX_FILE_BYTES = 64 * 1024 * 1024


class ProfileFolderError(OSError):
    """A file the folder refuses: too large."""


class ProfileFolder:
    """The files of one profile folder, named by :class:`ProfilePath` only.

    ``root`` is chosen by code or by the local user, never by an upload. Below
    it no link is followed or made: each path segment is opened relative to the
    folder before it, so no path string is ever checked and then opened, and a
    link reads as "no such file". A hard link is not looked for: only someone
    who can already write the folder can make one.

    Needs Linux or macOS.
    """

    SECURE = (
        os.open in os.supports_dir_fd
        and os.scandir in os.supports_fd
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    )

    def __init__(
        self,
        root: str | os.PathLike,
        *,
        create: bool = False,
        max_file_bytes: int = MAX_FILE_BYTES,
    ):
        self.require_support()
        self.root = Path(root)
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        self.max_file_bytes = max_file_bytes

    @classmethod
    def require_support(cls) -> None:
        """Raise on a system that cannot keep the promise above. A server asks at start."""
        if not cls.SECURE:
            raise RuntimeError(
                "researcher-profiles needs Linux or macOS: this system cannot open "
                "a file relative to a folder without following links"
            )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ProfileFolder({str(self.root)!r})"

    def files(self) -> dict[ProfilePath, int]:
        """Every regular file the folder holds, with its size, sorted by path.

        A file whose name is not a :class:`ProfilePath` is left out; see
        :meth:`unnamable`.
        """
        return self._walk()[0]

    def unnamable(self) -> list[str]:
        """The regular files no manifest could name (a ``%``, a backslash, ...), sorted."""
        return self._walk()[1]

    def read(self, path: ProfilePath) -> bytes | None:
        """The bytes of one file, or ``None`` when the folder holds no such regular file."""
        fd = self._open(path)
        if fd is None:
            return None
        try:
            chunks, total = [], 0
            while chunk := os.read(fd, 1 << 20):
                total += len(chunk)
                self._check_size(path, total)
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def stat(self, path: ProfilePath) -> os.stat_result | None:
        """One file's size and times, or ``None`` as :meth:`read`."""
        fd = self._open(path)
        if fd is None:
            return None
        try:
            return os.fstat(fd)
        finally:
            os.close(fd)

    def write(self, path: ProfilePath, data: bytes) -> None:
        """Write one file, making its folders. The old file stays until the new one is whole."""
        *dirs, name = self._checked(path).segments
        self._check_size(path, len(data))
        d = self._dir(dirs, create=True)
        tmp = f".{uuid.uuid4().hex}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE, 0o644, dir_fd=d)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
            except BaseException:
                os.unlink(tmp, dir_fd=d)
                raise
        finally:
            os.close(d)

    def delete(self, path: ProfilePath, *, prune: bool = False) -> bool:
        """Remove one file. ``False`` when the folder does not hold it.

        ``prune`` also removes the folders this leaves empty, below the root.
        """
        *dirs, name = self._checked(path).segments
        try:
            d = self._dir(dirs)
        except OSError as e:
            if e.errno in _GONE:
                return False
            raise
        try:
            os.unlink(name, dir_fd=d)
        except FileNotFoundError:
            return False
        finally:
            os.close(d)
        while prune and dirs:
            emptied = dirs.pop()
            d = self._dir(dirs)
            try:
                os.rmdir(emptied, dir_fd=d)
            except OSError:  # not empty
                break
            finally:
                os.close(d)
        return True

    # ------------------------------------------------------------------

    @staticmethod
    def _checked(path: ProfilePath) -> ProfilePath:
        if type(path) is not ProfilePath:
            raise TypeError(f"a ProfileFolder takes a ProfilePath, not {type(path).__name__}")
        return path

    def _check_size(self, path: ProfilePath, size: int) -> None:
        if size > self.max_file_bytes:
            raise ProfileFolderError(
                errno.EFBIG, f"{path} is larger than the {self.max_file_bytes} byte limit"
            )

    def _dir(self, segments, *, create: bool = False) -> int:
        """A descriptor for a folder below the root. The caller closes it."""
        fd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _CLOEXEC)
        try:
            for seg in segments:
                if create:
                    try:
                        os.mkdir(seg, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                below = os.open(seg, os.O_RDONLY | _DIR, dir_fd=fd)
                os.close(fd)
                fd = below
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _open(self, path: ProfilePath) -> int | None:
        """A descriptor for one regular file, or ``None``. The caller closes it."""
        *dirs, name = self._checked(path).segments
        try:
            d = self._dir(dirs)
            try:
                fd = os.open(name, os.O_RDONLY | _FILE, dir_fd=d)
            finally:
                os.close(d)
        except OSError as e:
            if e.errno in _GONE:
                return None
            raise
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        return fd

    def _walk(self) -> tuple[dict[ProfilePath, int], list[str]]:
        found: dict[ProfilePath, int] = {}
        unnamable: list[str] = []
        todo: list[tuple[str, ...]] = [()]
        while todo:
            dirs = todo.pop()
            try:
                fd = self._dir(dirs)
            except OSError as e:
                if dirs and e.errno in _GONE:  # gone, or swapped, since it was listed
                    continue
                raise
            try:
                with os.scandir(fd) as entries:
                    for e in entries:
                        if e.is_dir(follow_symlinks=False):
                            todo.append((*dirs, e.name))
                        elif e.is_file(follow_symlinks=False) and not _LEFTOVER.fullmatch(e.name):
                            rel = "/".join((*dirs, e.name))
                            path = ProfilePath.parse(rel)
                            if path is None:
                                unnamable.append(rel)
                            else:
                                found[path] = e.stat(follow_symlinks=False).st_size
            finally:
                os.close(fd)
        return dict(sorted(found.items())), sorted(unnamable)


__all__ = ["MAX_FILE_BYTES", "ProfileFolder", "ProfileFolderError"]
