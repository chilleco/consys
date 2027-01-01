"""Exercise insert conflicts without relying on the timing of parallel writers."""

from unittest.mock import Mock

import pytest

from consys._db import DuplicateKeyError
from consys.errors import ErrorRepeat
from consys.model import Attribute, BaseModel


def model_with_ids(*ids):
    collection = Mock()
    collection.count_documents.return_value = 0

    class Record(BaseModel):
        _name = "records"
        _db = {_name: collection}
        _next_id = Mock(side_effect=ids)

    return Record, collection


@pytest.mark.parametrize("field", ["_id", "id"])
def test_retry_generated_id(field):
    record, collection = model_with_ids(7, 8)
    collision = DuplicateKeyError("duplicate", details={"keyPattern": {field: 1}})
    collection.insert_one.side_effect = [collision, None]
    instance = record(title="new record")

    instance.save()

    documents = [call.args[0] for call in collection.insert_one.call_args_list]
    assert [(doc["_id"], doc["id"]) for doc in documents] == [(7, 7), (8, 8)]
    assert documents[1]["title"] == "new record"
    assert instance.id == 8
    assert instance.get_changes() == {}


@pytest.mark.parametrize("pattern", [{"title": 1}, {"id": 1, "title": 1}, None])
def test_unrelated_or_unknown_duplicate_not_retried(pattern):
    record, collection = model_with_ids(7)
    details = {"keyPattern": pattern} if pattern else None
    collection.insert_one.side_effect = DuplicateKeyError("duplicate", details=details)

    with pytest.raises(ErrorRepeat):
        record().save()

    collection.insert_one.assert_called_once()


def test_explicit_id_not_reassigned():
    record, collection = model_with_ids()
    collision = DuplicateKeyError("duplicate", details={"keyPattern": {"_id": 1}})
    collection.insert_one.side_effect = collision
    instance = record(id=7)

    with pytest.raises(ErrorRepeat):
        instance.save()

    assert instance.id == 7
    collection.insert_one.assert_called_once()
    record._next_id.assert_not_called()


def test_repeated_collisions_are_bounded_and_allow_a_later_save():
    record, collection = model_with_ids(7, 8, 9, 10)
    collision = DuplicateKeyError("duplicate", details={"keyPattern": {"_id": 1}})
    collection.insert_one.side_effect = [collision, collision, collision, None]
    instance = record()

    with pytest.raises(ErrorRepeat) as error:
        instance.save()

    assert error.value.__cause__ is collision
    assert collection.insert_one.call_count == 3
    assert instance.id == 0
    instance.save()
    assert instance.id == 10


@pytest.mark.parametrize("collisions", [1, 3])
def test_retry_with_positive_id_validator(collisions):
    record, collection = model_with_ids(7, 8, 9, 10)
    checked = []

    def positive_id(_collection, old, value):
        checked.append((old, value))
        return value > 0

    class PositiveIdRecord(record):
        id = Attribute(types=int, default=0, checking=positive_id)

    collision = DuplicateKeyError("duplicate", details={"keyPattern": {"_id": 1}})
    collection.insert_one.side_effect = [collision] * collisions + [None]
    instance = PositiveIdRecord()

    if collisions == 3:
        with pytest.raises(ErrorRepeat):
            instance.save()
        assert instance.id == 0

    instance.save()

    assert instance.id == 7 + collisions
    assert checked == [(0, value) for value in range(7, instance.id + 1)]


def test_retry_restores_explicit_zero_when_descriptor_defaults_to_none():
    record, collection = model_with_ids(7, 8, 9, 10)

    class NullableIdRecord(record):
        id = Attribute(types=int)

    collision = DuplicateKeyError("duplicate", details={"keyPattern": {"_id": 1}})
    collection.insert_one.side_effect = [collision] * 3 + [None]
    instance = NullableIdRecord(id=0)

    with pytest.raises(ErrorRepeat):
        instance.save()

    assert instance.id == 0
    instance.save()
    document = collection.insert_one.call_args.args[0]
    assert document["_id"] == document["id"] == instance.id == 10
    assert instance.get_changes() == {}


def test_other_duplicate_does_not_reserve_a_generated_id():
    record, collection = model_with_ids(7, 8)
    duplicate = DuplicateKeyError("duplicate", details={"keyPattern": {"title": 1}})
    collection.insert_one.side_effect = [duplicate, None]
    instance = record(title="taken")

    with pytest.raises(ErrorRepeat) as error:
        instance.save()

    assert error.value.__cause__ is duplicate
    collection.insert_one.assert_called_once()
    assert instance.id == 0
    instance.title = "available"
    instance.save()
    assert instance.id == 8


def test_unknown_insert_outcome_is_not_retried_or_reset():
    record, collection = model_with_ids(7)
    timeout = TimeoutError("outcome unknown")
    collection.insert_one.side_effect = timeout
    instance = record()

    with pytest.raises(TimeoutError) as error:
        instance.save()

    assert error.value is timeout
    assert instance.id == 7
    collection.insert_one.assert_called_once()
