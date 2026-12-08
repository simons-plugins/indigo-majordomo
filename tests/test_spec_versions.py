"""The version store: plain files, kept per automation, written atomically, and honest when it cannot do its job."""

import json
import os
from datetime import datetime

import pytest

import spec_versions
from spec_versions import KEEP, MAX_FILE_BYTES, MAX_TEXT_CHARS, SpecVersions, TextTooLarge, VersionError

WHEN = datetime(2026, 12, 8, 12, 0, 0)


@pytest.fixture
def store(tmp_path):
    return SpecVersions(str(tmp_path / "versions"))


def folder_of(store, auto_id="a"):
    return os.path.join(store.root, auto_id)


def files_of(store, auto_id="a"):
    return sorted(os.listdir(folder_of(store, auto_id)))


def save(store, text, auto_id="a", source="file", reason=""):
    return store.save(auto_id, text, WHEN, source, reason)


# -- saving ------------------------------------------------------------------------------------------------------


def test_the_first_save_makes_version_one_holding_the_text_exactly(store):
    text = '{"id": "a",\n "note": "café ☃"}\n\n'
    result = save(store, text, reason="first")
    assert result.number == 1
    assert files_of(store) == ["000001.json"]
    with open(os.path.join(folder_of(store), "000001.json"), encoding="utf-8") as handle:
        envelope = json.load(handle)
    assert envelope == {"format": 1, "number": 1, "saved_at": envelope["saved_at"], "source": "file",
                        "reason": "first", "text": text}
    assert datetime.fromisoformat(envelope["saved_at"]).utcoffset() is not None  # aware: it carries a UTC offset
    assert store.read("a", 1).text == text


def test_numbers_rise_and_identical_text_to_the_newest_saves_nothing(store):
    assert save(store, "one").number == 1
    assert save(store, "one").number is None  # a restart or a touch: nothing new
    assert save(store, "two").number == 2
    assert files_of(store) == ["000001.json", "000002.json"]


def test_text_equal_to_an_older_version_but_not_the_newest_is_a_real_change_and_saves(store):
    save(store, "one")
    save(store, "two")
    assert save(store, "one").number == 3
    assert [v.text for v in store.list("a").versions] == ["one", "two", "one"][::-1]


def test_the_source_and_reason_are_kept_per_version(store):
    save(store, "one")
    save(store, "two", source="apply", reason="dim the porch light")
    newest = store.list("a").versions[0]
    assert (newest.source, newest.reason) == ("apply", "dim the porch light")


def test_pruning_keeps_exactly_the_newest_twenty_and_numbers_keep_rising(store):
    results = [save(store, f"text {i}") for i in range(1, KEEP + 6)]
    assert [r.number for r in results] == list(range(1, KEEP + 6))
    assert files_of(store) == [f"{n:06d}.json" for n in range(6, KEEP + 6)]
    assert len(store.list("a").versions) == KEEP
    assert save(store, "after pruning").number == KEEP + 6  # never reused, though 1 to 5 are gone


def test_identical_text_after_pruning_is_still_compared_with_the_newest(store):
    for i in range(KEEP + 2):
        save(store, f"text {i}")
    assert save(store, f"text {KEEP + 1}").number is None


def test_versions_of_different_automations_are_separate(store):
    save(store, "x", auto_id="a")
    assert save(store, "x", auto_id="b").number == 1
    assert [os.path.basename(folder_of(store, i)) for i in ("a", "b")] == ["a", "b"]


# -- failing honestly --------------------------------------------------------------------------------------------


def test_a_folder_that_cannot_be_listed_fails_the_save_and_overwrites_nothing(store, monkeypatch):
    save(store, "one")
    save(store, "two")
    before = {n: open(os.path.join(folder_of(store), n), "rb").read() for n in files_of(store)}

    def cannot(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(spec_versions.os, "listdir", cannot)
    with pytest.raises(OSError):
        save(store, "three")  # the next number is unknown; guessing 1 would clobber version 1
    monkeypatch.undo()
    assert {n: open(os.path.join(folder_of(store), n), "rb").read() for n in files_of(store)} == before


def test_a_failed_write_leaves_no_version_and_no_temporary_file_and_can_be_retried(store, monkeypatch):
    save(store, "one")

    def cannot(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(spec_versions.os, "replace", cannot)
    with pytest.raises(OSError):
        save(store, "two")
    monkeypatch.undo()
    assert files_of(store) == ["000001.json"]
    assert save(store, "two").number == 2


def test_an_existing_version_file_is_never_overwritten(store, monkeypatch):
    save(store, "one")
    path = os.path.join(folder_of(store), "000001.json")
    original = open(path, "rb").read()
    monkeypatch.setattr(store, "_names", lambda folder: [])  # a listing that missed it (a race)
    with pytest.raises(FileExistsError):
        save(store, "two")
    assert open(path, "rb").read() == original


@pytest.mark.parametrize("content, why", [
    ("not json at all", "not valid JSON"),
    ('["a list"]', "not a JSON object"),
    ('{"format": 2, "number": 1}', "newer"),
    ('{"format": 1, "number": 7, "saved_at": "x", "source": "file", "reason": "", "text": "t"}', "number"),
    ('{"format": 1, "number": 1, "saved_at": "x", "source": "file", "reason": "", "text": 5}', "text"),
    ('{"format": 1, "number": 1}', "missing"),
    ("", "not valid JSON"),
])
def test_an_unreadable_version_is_listed_with_why_and_never_deleted_or_hidden(store, content, why):
    save(store, "good")
    bad = os.path.join(folder_of(store), "000001.json")
    with open(bad, "w", encoding="utf-8") as handle:
        handle.write(content)
    listing = store.list("a")
    assert listing.versions == []
    assert [u.file for u in listing.unreadable] == ["000001.json"] and why in listing.unreadable[0].why
    assert open(bad, encoding="utf-8").read() == content
    with pytest.raises(VersionError, match=why):
        store.read("a", 1)
    result = save(store, "good")  # the newest cannot be compared, so this saves, as number 2, beyond the bad one
    assert result.number == 2
    assert open(bad, encoding="utf-8").read() == content


def test_a_file_that_is_not_utf8_is_unreadable_not_a_crash(store):
    save(store, "good")
    with open(os.path.join(folder_of(store), "000001.json"), "wb") as handle:
        handle.write(b"\xff\xfe\x00")
    assert "UTF-8" in store.list("a").unreadable[0].why or "decode" in store.list("a").unreadable[0].why


def test_pruning_never_deletes_an_unreadable_version(store):
    save(store, "v1")
    bad = os.path.join(folder_of(store), "000001.json")
    with open(bad, "w", encoding="utf-8") as handle:
        handle.write("garbage")
    for i in range(2, KEEP + 5):
        save(store, f"v{i}")
    assert os.path.exists(bad)
    assert len(store.list("a").versions) == KEEP and len(store.list("a").unreadable) == 1


def test_a_failed_prune_does_not_undo_the_save_and_is_reported(store, monkeypatch):
    for i in range(KEEP):
        save(store, f"v{i}")

    def cannot(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(spec_versions.os, "remove", cannot)
    result = save(store, "one more")
    monkeypatch.undo()
    assert result.number == KEEP + 1 and result.prune_errors and "000001.json" in result.prune_errors[0]
    assert "000001.json" in files_of(store) and "000021.json" in files_of(store)


# -- the id is a path component -----------------------------------------------------------------------------------


BAD_IDS = ["../x", "a/b", "", "A", "Abc", "/etc/passwd", "a b", "a\n", "-a", "a-", "a--b", "..", ".", "a/../b",
           "a\x00b"]


@pytest.fixture
def untouchable(tmp_path):
    """A store whose folder lies under a regular file: any touch of the disk raises an OSError, not a ValueError."""
    (tmp_path / "blocker").write_text("a file, not a folder")
    return SpecVersions(str(tmp_path / "blocker" / "versions"))


@pytest.mark.parametrize("bad", BAD_IDS)
def test_a_bad_id_is_refused_before_the_disk_is_touched(untouchable, bad):
    with pytest.raises(ValueError, match="not a valid automation id"):
        untouchable.save(bad, "x", WHEN, "file", "")
    with pytest.raises(ValueError, match="not a valid automation id"):
        untouchable.list(bad)
    with pytest.raises(ValueError, match="not a valid automation id"):
        untouchable.read(bad, 1)


def test_a_traversal_id_creates_nothing_outside_the_folder(store, tmp_path):
    with pytest.raises(ValueError):
        save(store, "x", auto_id="../escape")
    assert sorted(os.listdir(tmp_path)) == []


def test_good_ids_include_digits_and_dashes(store):
    for auto_id in ("123", "porch-light", "a1-b2-c3"):
        assert save(store, "x", auto_id=auto_id).number == 1


# -- reading -----------------------------------------------------------------------------------------------------


def test_list_is_newest_first_with_size_and_works_for_an_automation_that_is_gone(store):
    save(store, "one")
    save(store, "two é")
    listing = store.list("a")
    assert [v.number for v in listing.versions] == [2, 1]
    assert listing.versions[0].size == len("two é".encode("utf-8")) and listing.unreadable == []


def test_list_of_an_automation_with_no_folder_is_empty_and_creates_nothing(store):
    assert store.list("nothing").versions == [] and not os.path.exists(store.root)


def test_list_of_a_folder_that_cannot_be_listed_raises_not_empty(store, monkeypatch):
    save(store, "one")

    def cannot(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(spec_versions.os, "listdir", cannot)
    with pytest.raises(VersionError, match="could not list"):
        store.list("a")


def test_read_of_a_number_that_does_not_exist_says_so(store):
    save(store, "one")
    with pytest.raises(VersionError, match="no version 5"):
        store.read("a", 5)


def test_a_version_that_vanishes_between_listing_and_reading_is_a_prune_not_an_error(store, monkeypatch):
    save(store, "one")
    save(store, "two")
    real = store._read_file

    def vanish(path, number):
        if number == 1:
            raise FileNotFoundError(path)
        return real(path, number)

    monkeypatch.setattr(store, "_read_file", vanish)
    assert [v.number for v in store.list("a").versions] == [2]


def test_a_huge_file_is_unreadable_not_read(store, monkeypatch):
    save(store, "one")
    monkeypatch.setattr(spec_versions, "MAX_FILE_BYTES", 10)
    assert "too large" in store.list("a").unreadable[0].why


# -- the fix round -----------------------------------------------------------------------------------------------


def only_for(name_part, real, error):
    """A replacement for an os or builtin function that raises `error` for paths naming `name_part`."""
    def replacement(path, *args, **kwargs):
        if name_part in str(path):
            raise error
        return real(path, *args, **kwargs)
    return replacement


def test_the_number_of_versions_kept_is_twenty():
    assert KEEP == 20  # the ADR, the docs and the action's help promise 20


def test_a_text_over_the_limit_saves_nothing_and_leaves_no_file_or_folder(store):
    with pytest.raises(TextTooLarge):
        save(store, "x" * (MAX_TEXT_CHARS + 1))
    assert not os.path.exists(store.root)
    save(store, "one")
    with pytest.raises(TextTooLarge):
        save(store, "x" * (MAX_TEXT_CHARS + 1))
    assert files_of(store) == ["000001.json"]


def test_the_largest_allowed_text_is_saved_and_read_back_even_at_the_worst_escaping(store):
    text = "\U0001F600" * MAX_TEXT_CHARS  # every character becomes 12 bytes of escapes
    assert save(store, text).number == 1
    assert os.path.getsize(os.path.join(folder_of(store), "000001.json")) < MAX_FILE_BYTES
    assert store.read("a", 1).text == text
    assert save(store, text).number is None  # and so the identical-text check still works


def test_read_of_a_missing_number_says_when_the_kept_numbers_could_not_be_listed(store, monkeypatch):
    save(store, "one")
    monkeypatch.setattr(spec_versions.os, "listdir", only_for("versions", os.listdir, PermissionError(13, "denied")))
    with pytest.raises(VersionError, match="could not be listed"):
        store.read("a", 5)


def test_a_temporary_file_is_removed_whatever_the_failure(store, monkeypatch):
    save(store, "one")

    def boom(*args, **kwargs):
        raise RuntimeError("not an OSError")

    monkeypatch.setattr(spec_versions.json, "dump", boom)
    with pytest.raises(RuntimeError):
        save(store, "two")
    monkeypatch.undo()
    assert files_of(store) == ["000001.json"]


def test_an_old_version_that_cannot_be_examined_is_left_and_reported(store, monkeypatch):
    for i in range(KEEP):
        save(store, f"v{i}")
    monkeypatch.setattr(spec_versions.os, "stat", only_for("000001.json", os.stat, PermissionError(13, "denied")))
    result = save(store, "one more")
    monkeypatch.undo()
    assert result.number == KEEP + 1 and result.pruned == 0
    assert len(result.prune_errors) == 1 and "could not examine old version 000001.json" in result.prune_errors[0]
    assert "000001.json" in files_of(store)


def test_a_normal_prune_counts_what_it_removed_and_a_file_that_vanishes_is_not_an_error(store, monkeypatch):
    for i in range(KEEP):
        save(store, f"v{i}")
    assert save(store, "next").pruned == 1
    real = store._read_file

    def vanish(path, number):
        if number == 2:
            raise FileNotFoundError(path)
        return real(path, number)

    monkeypatch.setattr(store, "_read_file", vanish)
    result = save(store, "after")
    assert result.pruned == 0 and result.prune_errors == ()  # 2 was the one to go, and had already gone


def test_a_file_that_cannot_be_opened_is_unreadable_and_still_listed(store, monkeypatch):
    save(store, "one")
    save(store, "two")
    import builtins
    monkeypatch.setattr(builtins, "open", only_for("000001.json", builtins.open, PermissionError(13, "denied")))
    listing = store.list("a")
    assert [v.number for v in listing.versions] == [2]
    assert [u.file for u in listing.unreadable] == ["000001.json"] and "could not be read" in listing.unreadable[0].why
    with pytest.raises(VersionError, match="could not be read"):
        store.read("a", 1)


def test_a_file_that_cannot_be_examined_is_unreadable_and_still_listed(store, monkeypatch):
    save(store, "one")
    save(store, "two")
    monkeypatch.setattr(spec_versions.os, "stat", only_for("000001.json", os.stat, PermissionError(13, "denied")))
    listing = store.list("a")
    assert [v.number for v in listing.versions] == [2]
    assert "could not be examined" in listing.unreadable[0].why
    with pytest.raises(VersionError, match="could not read version 1"):
        store.read("a", 1)


def test_files_that_are_not_exactly_a_version_name_are_ignored_and_do_not_set_the_next_number(store):
    save(store, "one")
    for stray in ("000002.json.tmp", "000009.json.bak", "x000003.json", "notes.txt"):
        with open(os.path.join(folder_of(store), stray), "w") as handle:
            handle.write("stray")
    listing = store.list("a")
    assert [v.number for v in listing.versions] == [1] and listing.unreadable == []
    assert save(store, "two").number == 2


def test_a_json_true_is_not_accepted_as_version_number_one(store):
    save(store, "one")
    path = os.path.join(folder_of(store), "000001.json")
    envelope = json.load(open(path, encoding="utf-8"))
    envelope["number"] = True
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(envelope, handle)
    listing = store.list("a")
    assert listing.versions == [] and "number" in listing.unreadable[0].why
