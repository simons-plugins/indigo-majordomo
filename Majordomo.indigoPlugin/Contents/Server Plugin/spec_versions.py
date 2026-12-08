"""Kept versions of each automation spec, as plain files (ADR-0007). Pure Python, no `indigo`.

Layout: `<root>/<automation id>/<number>.json`, one JSON envelope per version: `format`, `number`, `saved_at` (with a
UTC offset), `source` (`file`, later `apply` and `rollback`), `reason` (one line, may be empty) and `text`, the spec
exactly as it was loaded. Numbers rise per automation and are never reused: the next number is the highest number
present, in any file, readable or not, plus one, and pruning only removes the oldest, so the highest always stays.

Writing (`save`) is for the plugin's loop only. Reading (`list`, `read`) is also called from an agent action's thread:
that is safe because a version file is written whole under a temporary name and then moved into place with
`os.replace`, so a reader sees a complete file or none, and nothing here keeps state.

Failing honestly:
- A folder that cannot be listed means the next number is unknown, so the save fails. It never guesses 1.
- A save never overwrites a version file, and a failed save leaves no version and no temporary file.
- A version file that cannot be read, is not valid JSON, has the wrong shape or is of a newer format is listed as
  unreadable with the reason. It is never deleted, never pruned, and never left out of an answer.
- The id is a path component, so it must fully match the spec id pattern, checked before any disk access.
"""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from spec_validation import ID_RE

FORMAT = 1
KEEP = 20  # versions kept per automation
# Nothing limits the size of a spec file, so `save` refuses a text over MAX_TEXT_CHARS. The envelope is written with
# ASCII escapes, so one character takes at most 12 bytes (a character outside the BMP is two \\uXXXX escapes of 6), and
# 256 K characters take at most 3 MiB plus a few hundred bytes of envelope: always under MAX_FILE_BYTES, so a version
# that was saved can always be read back (and compared, and pruned).
MAX_TEXT_CHARS = 256 * 1024
MAX_FILE_BYTES = 4 * 1024 * 1024
_NAME = re.compile(r"([0-9]{6,})\.json")
_FIELDS = (("saved_at", str), ("source", str), ("reason", str), ("text", str))


class VersionError(Exception):
    """A version could not be listed or read; the message says why and names the file or folder."""


class TextTooLarge(VersionError):
    """A text over MAX_TEXT_CHARS: a save of it can never succeed, so it is not worth retrying."""


@dataclass(frozen=True)
class Version:
    number: int
    saved_at: str
    source: str
    reason: str
    size: int  # bytes of spec text
    text: str


@dataclass(frozen=True)
class Unreadable:
    file: str
    why: str


@dataclass(frozen=True)
class Listing:
    versions: list  # readable versions, newest first
    unreadable: list = field(default_factory=list)  # `Unreadable`, newest first


@dataclass(frozen=True)
class SaveResult:
    number: Optional[int]  # None: the text equals the newest kept version, so nothing was saved
    pruned: int = 0
    prune_errors: tuple = ()  # old versions that could not be removed (the save itself worked)


class SpecVersions:
    def __init__(self, root: str):
        self.root = root  # nothing is created until a save

    # -- ids and names ---------------------------------------------------------------------------------------

    def _folder(self, auto_id) -> str:
        if not isinstance(auto_id, str) or not ID_RE.fullmatch(auto_id):
            raise ValueError(f"{auto_id!r} is not a valid automation id (lower-case letters and digits, single "
                             "dashes between words)")
        return os.path.join(self.root, auto_id)

    @staticmethod
    def _file(number: int) -> str:
        return f"{number:06d}.json"

    def _names(self, folder: str) -> list:
        """(number, file name) of every version-shaped file, oldest first. Raises OSError if it cannot list."""
        found = []
        for name in os.listdir(folder):
            match = _NAME.fullmatch(name)
            if match:
                found.append((int(match.group(1)), name))
        return sorted(found)

    # -- reading -----------------------------------------------------------------------------------------------

    def _read_file(self, path: str, number: int) -> Version:
        """One version, or VersionError saying why not. FileNotFoundError is passed on: the file went (a prune)."""
        size = os.stat(path).st_size
        if size > MAX_FILE_BYTES:
            raise VersionError(f"too large to read ({size} bytes)")
        try:
            with open(path, encoding="utf-8") as handle:
                raw = handle.read()
        except FileNotFoundError:
            raise
        except UnicodeDecodeError as exc:
            raise VersionError(f"not valid UTF-8 text ({exc.reason})") from None
        except OSError as exc:
            raise VersionError(f"could not be read ({type(exc).__name__}: {exc})") from None
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise VersionError(f"not valid JSON ({exc})") from None
        if not isinstance(data, dict):
            raise VersionError("not a JSON object")
        fmt = data.get("format")
        if isinstance(fmt, int) and not isinstance(fmt, bool) and fmt > FORMAT:
            raise VersionError(f"written in a newer format ({fmt}; this plugin reads up to {FORMAT}), so it was "
                               "left alone")
        if fmt != FORMAT:
            raise VersionError(f"unknown format {fmt!r}")
        missing = [key for key, _ in _FIELDS if key not in data]
        if missing or "number" not in data:
            raise VersionError("missing " + ", ".join(missing + (["number"] if "number" not in data else [])))
        if data["number"] != number or isinstance(data["number"], bool):
            raise VersionError(f"holds number {data['number']!r}, but the file name says {number}")
        for key, kind in _FIELDS:
            if not isinstance(data[key], kind):
                raise VersionError(f"{key} is not text")
        return Version(number, data["saved_at"], data["source"], data["reason"], len(data["text"].encode("utf-8")),
                       data["text"])

    def list(self, auto_id: str) -> Listing:
        """Every kept version of an automation, newest first, with the files that could not be read. An automation
        that never had a version, or whose folder is missing, is an empty listing; a folder that exists and cannot
        be listed is a VersionError (not an empty answer)."""
        folder = self._folder(auto_id)
        try:
            names = self._names(folder)
        except FileNotFoundError:
            return Listing([], [])
        except OSError as exc:
            raise VersionError(f"could not list the versions of {auto_id!r} in {folder}: "
                               f"{type(exc).__name__}: {exc}") from None
        versions, unreadable = [], []
        for number, name in reversed(names):
            try:
                versions.append(self._read_file(os.path.join(folder, name), number))
            except FileNotFoundError:
                continue  # pruned between the listing and now: it was the oldest, and is meant to go
            except VersionError as exc:
                unreadable.append(Unreadable(name, str(exc)))
            except OSError as exc:
                unreadable.append(Unreadable(name, f"could not be examined ({type(exc).__name__}: {exc})"))
        return Listing(versions, unreadable)

    def read(self, auto_id: str, number: int) -> Version:
        """One version, or VersionError (no such version, or it cannot be read, with why)."""
        folder = self._folder(auto_id)
        name = self._file(number)
        try:
            return self._read_file(os.path.join(folder, name), number)
        except FileNotFoundError:
            try:
                have = [n for n, _ in self._names(folder)]
            except FileNotFoundError:
                have = []
            except OSError as exc:
                raise VersionError(f"automation {auto_id!r} has no version {number}, and the numbers kept could not "
                                   f"be listed ({type(exc).__name__}: {exc})") from None
            raise VersionError(f"automation {auto_id!r} has no version {number}"
                               + (f"; the numbers kept are {', '.join(str(n) for n in reversed(have))}" if have
                                  else "")) from None
        except VersionError as exc:
            raise VersionError(f"version {number} of {auto_id!r} ({name}) is {exc}") from None
        except OSError as exc:
            raise VersionError(f"could not read version {number} of {auto_id!r}: {type(exc).__name__}: {exc}") \
                from None

    # -- writing (the plugin's loop only) -----------------------------------------------------------------------------

    def save(self, auto_id: str, text: str, when: datetime, source: str, reason: str = "") -> SaveResult:
        """Keep `text` as the newest version of `auto_id`, unless it equals the newest kept version. Raises
        ValueError for an id that is not valid (before any disk access) and OSError when it cannot save; a save
        that raises has changed nothing."""
        folder = self._folder(auto_id)
        if len(text) > MAX_TEXT_CHARS:
            raise TextTooLarge(f"the text is {len(text)} characters, over the limit of {MAX_TEXT_CHARS} for a kept "
                               "version")
        os.makedirs(folder, exist_ok=True)
        names = self._names(folder)  # OSError here: the next number is unknown, so there is no save
        if names:
            number, name = names[-1]
            try:
                if self._read_file(os.path.join(folder, name), number).text == text:
                    return SaveResult(None)
            except (VersionError, FileNotFoundError):
                pass  # the newest cannot be compared, so this text is kept as a new version
        number = names[-1][0] + 1 if names else 1
        path = os.path.join(folder, self._file(number))
        if os.path.exists(path):
            raise FileExistsError(f"{path} already exists; a version is never overwritten")
        envelope = {"format": FORMAT, "number": number, "saved_at": when.astimezone().isoformat(timespec="seconds"),
                    "source": source, "reason": reason, "text": text}
        temp = path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(envelope, handle, indent=1, sort_keys=True)
            os.replace(temp, path)
        except BaseException:  # whatever went wrong, no temporary file is left behind
            try:
                os.remove(temp)
            except OSError:
                pass
            raise
        return self._prune(folder, names + [(number, self._file(number))], number)

    def _prune(self, folder: str, names: list, number: int) -> SaveResult:
        pruned, errors = 0, []
        for old, name in names[:-KEEP]:
            path = os.path.join(folder, name)
            try:
                self._read_file(path, old)
            except FileNotFoundError:
                continue
            except VersionError:
                continue  # unreadable is never deleted for being unreadable
            except OSError as exc:  # could not be examined: left alone, and said
                errors.append(f"could not examine old version {name}: {type(exc).__name__}: {exc}")
                continue
            try:
                os.remove(path)
            except OSError as exc:
                errors.append(f"could not remove old version {name}: {type(exc).__name__}: {exc}")
            else:
                pruned += 1
        return SaveResult(number, pruned, tuple(errors))
