import pytest

from altdock.errors import DuplicateGroupError, GroupNotFoundError, ValidationError
from altdock.storage.groups import GroupRepository


def test_add_and_list_keep_order(groups: GroupRepository) -> None:
    a = groups.add("Farm")
    b = groups.add("Main", color="#ff0000")
    assert [g.name for g in groups.list_all()] == ["Farm", "Main"]
    assert (a.position, b.position) == (0, 1)
    assert b.color == "#ff0000"


def test_names_are_unique_case_insensitively(groups: GroupRepository) -> None:
    groups.add("Farm")
    with pytest.raises(DuplicateGroupError):
        groups.add("farm")


def test_invalid_names_are_rejected(groups: GroupRepository) -> None:
    with pytest.raises(ValidationError):
        groups.add("   ")
    with pytest.raises(ValidationError):
        groups.add("x" * 41)


def test_rename_and_missing(groups: GroupRepository) -> None:
    g = groups.add("Old")
    assert groups.rename(g.id, "New").name == "New"
    with pytest.raises(GroupNotFoundError):
        groups.rename(999, "Nope")


def test_rename_to_existing_name_fails(groups: GroupRepository) -> None:
    groups.add("A")
    b = groups.add("B")
    with pytest.raises(DuplicateGroupError):
        groups.rename(b.id, "a")


def test_delete_missing_group(groups: GroupRepository) -> None:
    with pytest.raises(GroupNotFoundError):
        groups.delete(123)
