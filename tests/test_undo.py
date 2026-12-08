import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from textwrap import dedent

import pytest
from pycrdt import Array, Doc, IdSet, Map, StackItem, Text, UndoManager


def undo_redo(data, undo_manager, val0, val1, val3):
    assert undo_manager.can_undo()
    undone = undo_manager.undo()
    assert undone
    assert data.to_py() == val1
    assert undo_manager.can_undo()
    undone = undo_manager.undo()
    assert undone
    assert data.to_py() == val0
    assert not undo_manager.can_undo()
    undone = undo_manager.undo()
    assert not undone
    assert undo_manager.can_redo()
    redone = undo_manager.redo()
    assert redone
    assert data.to_py() == val1
    assert undo_manager.can_redo()
    redone = undo_manager.redo()
    assert redone
    assert data.to_py() == val3
    assert not undo_manager.can_redo()
    redone = undo_manager.redo()
    assert not redone
    assert undo_manager.can_undo()
    undo_manager.clear()
    assert not undo_manager.can_undo()


def test_text_undo():
    doc = Doc()
    doc["data"] = data = Text()
    undo_manager = UndoManager(scopes=[data], capture_timeout_millis=0)
    val0 = ""
    val1 = "Hello"
    val2 = ", World!"
    val3 = val1 + val2
    data += val1
    assert data.to_py() == val1
    data += val2
    assert data.to_py() == val3
    undo_redo(data, undo_manager, val0, val1, val3)


def test_array_undo():
    doc = Doc()
    doc["data"] = data = Array()
    undo_manager = UndoManager(scopes=[data], capture_timeout_millis=0)
    val0 = []
    val1 = ["foo"]
    val2 = ["bar"]
    val3 = val1 + val2
    data += val1
    assert data.to_py() == val1
    data += val2
    assert data.to_py() == val3
    undo_redo(data, undo_manager, val0, val1, val3)


def test_map_undo():
    doc = Doc()
    doc["data"] = data = Map()
    undo_manager = UndoManager(scopes=[data], capture_timeout_millis=0)
    val0 = {}
    val1 = {"key0": "val0"}
    val2 = {"key1": "val1"}
    val3 = dict(**val1, **val2)
    data.update(val1)
    assert data.to_py() == val1
    data.update(val2)
    assert data.to_py() == val3
    undo_redo(data, undo_manager, val0, val1, val3)


def test_scopes():
    doc = Doc()
    doc["text"] = text = Text()
    doc["array"] = array = Array()
    doc["map"] = map = Map()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    text += "Hello"
    text += ", World!"
    assert str(text) == "Hello, World!"
    undo_manager.undo()
    assert str(text) == "Hello"

    array.append(0)
    assert array.to_py() == [0]
    undo_manager.undo()
    assert array.to_py() == [0]
    undo_manager.expand_scope(array)
    array.append(1)
    assert array.to_py() == [0, 1]
    undo_manager.undo()
    assert array.to_py() == [0]

    map["key0"] = "val0"
    assert map.to_py() == {"key0": "val0"}
    undo_manager.undo()
    assert map.to_py() == {"key0": "val0"}
    undo_manager.expand_scope(map)
    map["key1"] = "val1"
    assert map.to_py() == {"key0": "val0", "key1": "val1"}
    undo_manager.undo()
    assert map.to_py() == {"key0": "val0"}


def test_undo_redo_stacks():
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    assert len(undo_manager.undo_stack) == 0
    assert len(undo_manager.redo_stack) == 0
    text += "Hello"
    assert len(undo_manager.undo_stack) == 1
    assert len(undo_manager.redo_stack) == 0
    text += ", World!"
    assert len(undo_manager.undo_stack) == 2
    assert len(undo_manager.redo_stack) == 0
    undo_manager.undo()
    assert len(undo_manager.undo_stack) == 1
    assert len(undo_manager.redo_stack) == 1
    undo_manager.undo()
    assert len(undo_manager.undo_stack) == 0
    assert len(undo_manager.redo_stack) == 2


def test_clear_across_subdocuments_in_the_same_tree():
    parent = Doc()
    children = parent.get("children", type=Array)
    left = Doc()
    right = Doc()
    children.extend([left, right])
    left_text = left.get("text", type=Text)
    right_text = right.get("text", type=Text)
    manager = UndoManager(scopes=[left_text, right_text], capture_timeout_millis=0)

    left_text += "left"
    right_text += "right"
    assert manager.undo()
    assert str(right_text) == ""
    assert str(left_text) == "left"

    manager.clear()
    assert not manager.can_undo()
    assert not manager.can_redo()


def test_origin():
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    class Origin:
        pass

    origin = Origin()
    undo_manager.include_origin(origin)
    text += "Hello"
    assert not undo_manager.can_undo()
    with doc.transaction(origin=origin):
        text += ", World!"
    assert str(text) == "Hello, World!"
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == "Hello"
    assert not undo_manager.can_undo()
    undo_manager.exclude_origin(origin)
    text += ", World!"
    assert str(text) == "Hello, World!"
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == "Hello"
    assert not undo_manager.can_undo()


def test_origin_in_observer_during_undo_redo():
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    origin = undo_manager.origin
    assert isinstance(origin, int)
    other_manager = UndoManager()
    assert other_manager.origin != origin
    origins = []

    def callback(event):
        origins.append(event.transaction.origin)

    text.observe(callback)
    text += "Hello"
    undo_manager.undo()
    undo_manager.redo()

    assert origins[0] is None
    assert origins[1] == origin
    assert origins[2] == origin
    assert undo_manager.origin == origin


def test_timestamp():
    timestamp = 0
    timestamp_called = 0

    def timestamp_callback():
        nonlocal timestamp, timestamp_called
        timestamp_called += 1
        return timestamp

    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(
        scopes=[text], capture_timeout_millis=1, timestamp=timestamp_callback
    )
    text += "a"
    timestamp += 1
    text += "b"
    text += "c"
    timestamp += 1
    undo_manager.undo()
    assert str(text) == "a"
    assert timestamp_called == 4


@pytest.mark.anyio
@pytest.mark.parametrize("async_transaction", [False, True])
async def test_timestamp_exceptions(async_transaction):
    doc = Doc()
    text = doc.get("text", type=Text)
    error = ValueError("clock failed")
    fail = True

    def clock():
        if fail:
            raise error
        return 1

    manager = UndoManager(timestamp=clock)
    manager.expand_scope(text)
    observed = []

    def observer(event):
        observed.append(event)
        raise RuntimeError("observer failed")

    subscription = doc.observe(observer)
    with pytest.RaisesGroup(ValueError, RuntimeError) as exc_info:
        if async_transaction:
            async with doc.transaction():
                text += "a"
                assert not observed
        else:
            with doc.transaction():
                text += "a"
                assert not observed

    assert exc_info.group_contains(ValueError, match="clock failed")
    assert len(observed) == 1
    assert exc_info.group_contains(RuntimeError, match="observer failed")
    assert str(text) == "a"
    assert doc._txn is None
    assert not doc._exceptions
    doc.unobserve(subscription)
    fail = False
    text += "b"
    assert str(text) == "ab"
    assert manager.undo()
    assert str(text) == "a"


@pytest.mark.parametrize(
    ("invalid", "error_type"),
    [(1.5, TypeError), (-1, OverflowError), (2**64, OverflowError), (None, KeyboardInterrupt)],
)
def test_timestamp_invalid_result_or_interrupt(invalid, error_type):
    doc = Doc()
    text = doc.get("text", type=Text)
    timestamps = iter([1, invalid, 2])

    def clock():
        value = next(timestamps)
        if value is None:
            raise KeyboardInterrupt
        return value

    manager = UndoManager(scopes=[text], timestamp=clock)
    observed = []
    doc.observe(observed.append)
    text += "a"
    with pytest.RaisesGroup(error_type):
        text += "b"
    text += "c"
    assert len(observed) == 3
    assert len(manager.undo_stack) == 1


@pytest.mark.parametrize("first_timestamp", [1, 1.5])
def test_timestamp_preserves_pending_observer_interrupt(first_timestamp):
    doc = Doc()
    text = doc.get("text", type=Text)
    timestamps = iter([first_timestamp, 2])

    def interrupt(event):
        raise KeyboardInterrupt

    subscription = text.observe(interrupt)
    manager = UndoManager(scopes=[text], timestamp=lambda: next(timestamps))
    with pytest.raises(KeyboardInterrupt):
        text += "a"
    text.unobserve(subscription)
    with doc.transaction():
        pass
    text += "b"
    assert manager.can_undo()


def test_timestamp_exceptions_multiple_docs():
    docs = [Doc(), Doc()]
    texts = [doc.get("text", type=Text) for doc in docs]

    def clock():
        raise ValueError("clock failed")

    manager = UndoManager(scopes=texts, timestamp=clock)
    with docs[0].transaction():
        with pytest.RaisesGroup(ValueError):
            texts[1] += "a"
        assert not docs[0]._exceptions
    with pytest.RaisesGroup(ValueError):
        texts[0] += "b"
    assert manager.can_undo()


def test_timestamp_exceptions_nested_commits():
    docs = [Doc(), Doc()]
    texts = [doc.get("text", type=Text) for doc in docs]

    def clock():
        raise ValueError("clock failed")

    manager = UndoManager(scopes=texts, timestamp=clock)
    inner_errors = []

    def observer(event):
        outer_errors = list(docs[0]._exceptions)
        with pytest.RaisesGroup(ValueError) as exc_info:
            texts[1] += "inner"
        inner_errors.append(exc_info.value)
        assert docs[0]._exceptions == outer_errors

    docs[0].observe(observer)
    with pytest.RaisesGroup(ValueError):
        texts[0] += "outer"
    assert len(inner_errors) == 1
    assert all(not doc._exceptions for doc in docs)
    assert [str(text) for text in texts] == ["outer", "inner"]
    assert manager.can_undo()


def test_timestamp_exceptions_concurrent_commits():
    barrier = threading.Barrier(2, timeout=5)
    docs = [Doc(), Doc()]
    texts = [doc.get("text", type=Text) for doc in docs]

    def clock(index):
        barrier.wait()
        raise ValueError(f"clock {index} failed")

    managers = [
        UndoManager(scopes=[text], timestamp=lambda index=index: clock(index))
        for index, text in enumerate(texts)
    ]

    def edit(index):
        with pytest.RaisesGroup(ValueError) as exc_info:
            texts[index] += "a"
        return exc_info.value

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(edit, index) for index in range(2)]
        errors = [future.result(timeout=10) for future in futures]

    for index, error in enumerate(errors):
        assert str(error.exceptions[0]) == f"clock {index} failed"
        assert not docs[index]._exceptions
        assert managers[index].can_undo()


def test_timestamp_exceptions_undo_redo():
    doc = Doc()
    text = doc.get("text", type=Text)
    fail = False

    def clock():
        if fail:
            raise ValueError("clock failed")
        return 10

    manager = UndoManager(scopes=[text], timestamp=clock)
    text += "a"
    fail = True
    with pytest.RaisesGroup(ValueError, match="Timestamp callback error"):
        manager.undo()
    assert str(text) == ""
    with pytest.RaisesGroup(ValueError, match="Timestamp callback error"):
        manager.redo()
    assert str(text) == "a"
    fail = False
    assert manager.undo()
    assert str(text) == ""


def test_reset():
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], timestamp=lambda: 1)
    text += "a"
    text += "b"

    undo_manager.reset()
    text += "c"

    assert len(undo_manager.undo_stack) == 2
    undo_manager.undo()
    assert str(text) == "ab"
    undo_manager.undo()
    assert str(text) == ""


def test_stack_item_serialization():
    """Test serializing and deserializing a StackItem"""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Make some changes
    text += "Hello"
    text += ", World!"

    # Get a stack item
    undo_stack = undo_manager.undo_stack
    assert len(undo_stack) == 2
    original_item = undo_stack[0]

    # Serialize IdSets
    deletions_bytes = original_item.deletions.encode()
    insertions_bytes = original_item.insertions.encode()
    assert isinstance(deletions_bytes, bytes)
    assert isinstance(insertions_bytes, bytes)

    # Deserialize and reconstruct StackItem
    deletions = IdSet.decode(deletions_bytes)
    insertions = IdSet.decode(insertions_bytes)
    restored_item = StackItem(doc, deletions, insertions)
    assert restored_item is not None

    # Verify the deletions and insertions are preserved
    assert original_item.deletions.encode() == restored_item.deletions.encode()
    assert original_item.insertions.encode() == restored_item.insertions.encode()


def test_stack_item_deletions_insertions():
    """Test accessing deletions and insertions from StackItem"""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Make a change
    text += "Hello"

    # Get the stack item
    undo_stack = undo_manager.undo_stack
    assert len(undo_stack) == 1
    item = undo_stack[0]

    # Access deletions and insertions (now properties)
    deletions = item.deletions
    insertions = item.insertions

    # They should be IdSet objects
    assert deletions is not None
    assert insertions is not None

    # They should be encodable
    deletions_bytes = deletions.encode()
    insertions_bytes = insertions.encode()
    assert isinstance(deletions_bytes, bytes)
    assert isinstance(insertions_bytes, bytes)


def test_stack_item_multiple_changes():
    """Test serialization with multiple types of changes"""
    doc = Doc()
    doc["text"] = text = Text()
    doc["array"] = array = Array()
    undo_manager = UndoManager(scopes=[text, array], capture_timeout_millis=0)

    # Make various changes
    text += "Hello"
    array.append(1)
    array.append(2)
    text += " World"

    # Get all stack items
    undo_stack = undo_manager.undo_stack
    assert len(undo_stack) == 4

    # Serialize and deserialize all items
    for original_item in undo_stack:
        deletions_bytes = original_item.deletions.encode()
        insertions_bytes = original_item.insertions.encode()
        deletions = IdSet.decode(deletions_bytes)
        insertions = IdSet.decode(insertions_bytes)
        restored_item = StackItem(doc, deletions, insertions)

        # Verify they match
        assert original_item.deletions.encode() == restored_item.deletions.encode()
        assert original_item.insertions.encode() == restored_item.insertions.encode()


def test_undo_from_restored_stack():
    """Test restoring a StackItem and using it in a new UndoManager"""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Make some changes
    text += "Hello"
    text += ", World!"

    # Get and save the first stack item
    assert len(undo_manager.undo_stack) == 2
    saved_item = undo_manager.undo_stack[0]

    # Serialize IdSets
    deletions_bytes = saved_item.deletions.encode()
    insertions_bytes = saved_item.insertions.encode()

    # Clear the undo manager
    undo_manager.clear()
    assert len(undo_manager.undo_stack) == 0
    assert str(text) == "Hello, World!"

    # Restore the item from bytes with the correct doc GUID
    deletions = IdSet.decode(deletions_bytes)
    insertions = IdSet.decode(insertions_bytes)
    restored_item = StackItem(doc, deletions, insertions)

    # Create new undo manager with the restored stack
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=[restored_item],
        redo_stack=[],
        capture_timeout_millis=0,
    )
    assert len(undo_manager.undo_stack) == 1

    # Verify we can undo with the restored item
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == ", World!"


def test_undo_multiple_from_restored():
    """Test restoring multiple StackItems"""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Make changes
    text += "First"
    text += " Second"
    text += " Third"

    # Save all items
    assert len(undo_manager.undo_stack) == 3
    saved_items = [item for item in undo_manager.undo_stack]

    # Clear and restore
    undo_manager.clear()
    assert len(undo_manager.undo_stack) == 0

    # Create new undo manager with all saved items
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=saved_items,
        redo_stack=[],
        capture_timeout_millis=0,
    )

    assert len(undo_manager.undo_stack) == 3

    # Undo all changes
    undo_manager.undo()
    assert str(text) == "First Second"
    undo_manager.undo()
    assert str(text) == "First"
    undo_manager.undo()
    assert str(text) == ""


def test_undo_from_restored_stack_deletion():
    """Restore a deletion StackItem and undo to restore deleted content."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Insert initial content -> first stack item
    text += "Hello world"
    assert str(text) == "Hello world"
    assert len(undo_manager.undo_stack) == 1

    # Perform deletion of suffix -> second stack item represents deletion
    del text[6:]
    assert str(text) == "Hello "
    assert len(undo_manager.undo_stack) == 2
    deletion_item = undo_manager.undo_stack[-1]

    # Serialize the deletion stack item
    deletions_bytes = deletion_item.deletions.encode()
    insertions_bytes = deletion_item.insertions.encode()
    # Clear manager state (drops both items but leaves document as-is)
    undo_manager.clear()
    assert len(undo_manager.undo_stack) == 0
    assert str(text) == "Hello "

    # Recreate StackItem from bytes with the correct doc GUID
    deletions = IdSet.decode(deletions_bytes)
    insertions = IdSet.decode(insertions_bytes)
    restored = StackItem(doc, deletions, insertions)
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=[restored],
        redo_stack=[],
        capture_timeout_millis=0,
    )
    assert len(undo_manager.undo_stack) == 1
    assert undo_manager.can_undo()

    # Undo should revert the deletion restoring original content
    undo_manager.undo()
    assert str(text) == "Hello world"
    assert not undo_manager.can_undo()


def test_stack_item_merge_and_undo():
    """Merging two stack items should allow undoing both changes at once."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    text += "Hello"
    text += " world"
    assert len(undo_manager.undo_stack) == 2
    item1, item2 = undo_manager.undo_stack

    merged = StackItem.merge(item1, item2)

    # Clear existing items and create new manager with merged item
    undo_manager.clear()
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=[merged],
        redo_stack=[],
        capture_timeout_millis=0,
    )
    assert len(undo_manager.undo_stack) == 1
    assert str(text) == "Hello world"

    # Undo should remove both insertions
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == ""
    assert not undo_manager.can_undo()


def test_stack_item_merge_with_meta_handler():
    """Test merging two stack items with conflicting metadata using dicts (yjs-like)."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    text += "Hello"
    text += " world"
    assert len(undo_manager.undo_stack) == 2
    item1, item2 = undo_manager.undo_stack

    # Create new stack items with conflicting metadata (using dicts like yjs)
    meta1 = {"cursor": 5, "user": "alice"}
    meta2 = {"cursor": 11, "user": "bob"}
    item_with_meta1 = StackItem[dict](doc, item1.deletions, item1.insertions, meta1)
    item_with_meta2 = StackItem[dict](doc, item2.deletions, item2.insertions, meta2)

    # Verify the items have different metadata
    assert item_with_meta1.meta == meta1
    assert item_with_meta2.meta == meta2

    # Create a handler that resolves conflicts by merging dicts
    def meta_conflict_handler(meta_a: dict, meta_b: dict) -> dict:
        # Merge two metadata dicts, preferring values from meta_b
        result = {}
        if meta_a:
            result.update(meta_a)
        if meta_b:
            result.update(meta_b)
        return result

    # Merge with handler
    merged = StackItem.merge(item_with_meta1, item_with_meta2, meta_conflict_handler)

    # Verify the metadata was merged according to the handler
    assert merged.meta == {"cursor": 11, "user": "bob"}

    # Verify merged item works correctly in undo operations
    undo_manager.clear()
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=[merged],
        redo_stack=[],
        capture_timeout_millis=0,
    )
    assert len(undo_manager.undo_stack) == 1
    assert str(text) == "Hello world"

    # Undo should still work correctly
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == ""


def test_stack_item_merge_without_meta_handler():
    """Test merging two stack items with conflicting metadata - default resolution."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    text += "Hello"
    text += " world"
    assert len(undo_manager.undo_stack) == 2
    item1, item2 = undo_manager.undo_stack

    # Create new stack items with conflicting metadata (using dicts like yjs)
    meta1 = {"cursor": 5, "user": "alice"}
    meta2 = {"cursor": 11, "user": "bob"}
    item_with_meta1 = StackItem[dict](doc, item1.deletions, item1.insertions, meta1)
    item_with_meta2 = StackItem[dict](doc, item2.deletions, item2.insertions, meta2)

    # Verify the items have different metadata
    assert item_with_meta1.meta == meta1
    assert item_with_meta2.meta == meta2

    # Merge with handler
    merged = StackItem.merge(item_with_meta1, item_with_meta2)

    # Verify the metadata was merged using the default (first item's metadata wins)
    assert merged.meta == {"cursor": 5, "user": "alice"}


def test_stack_item_merge_handler_error():
    """Test that errors in merge handler are propagated."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    text += "Hello"
    text += " world"
    assert len(undo_manager.undo_stack) == 2
    item1, item2 = undo_manager.undo_stack

    # Create items with metadata
    item_with_meta1 = StackItem(doc, item1.deletions, item1.insertions, {"value": 1})
    item_with_meta2 = StackItem(doc, item2.deletions, item2.insertions, {"value": 2})

    # Handler that raises an exception
    def failing_handler(meta_a, meta_b):
        raise ValueError("Handler failed intentionally")

    # Merge should propagate the error
    with pytest.raises(ValueError, match="Handler failed intentionally"):
        StackItem.merge(item_with_meta1, item_with_meta2, failing_handler)


def test_stack_item_constructor_with_metadata():
    """Test creating StackItems with custom metadata using the constructor."""
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)

    # Make a change to create a stack item
    text += "Hello"
    assert len(undo_manager.undo_stack) == 1
    original_item = undo_manager.undo_stack[0]

    # Create a new StackItem with custom metadata
    item_with_metadata = StackItem[str](
        doc, original_item.deletions, original_item.insertions, "cursor_position:5"
    )

    # Verify metadata is set correctly
    assert item_with_metadata.meta == "cursor_position:5"

    # Create another with different metadata
    item_with_metadata2 = StackItem(
        doc, original_item.deletions, original_item.insertions, "user:alice"
    )
    assert item_with_metadata2.meta == "user:alice"

    # Verify items without explicit metadata get None
    item_without_meta = StackItem(doc, original_item.deletions, original_item.insertions)
    assert item_without_meta.meta is None

    # Verify it can be used in an UndoManager
    undo_manager.clear()
    undo_manager = UndoManager(
        scopes=[text],
        undo_stack=[item_with_metadata],
        redo_stack=[],
        capture_timeout_millis=0,
    )

    # Verify undo works with item with metadata
    assert str(text) == "Hello"
    assert undo_manager.can_undo()
    undo_manager.undo()
    assert str(text) == ""


@pytest.mark.parametrize("method", ["undo", "redo"])
def test_undo_redo_in_transaction(method):
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    text += "Hello"
    text += ", World!"
    if method == "redo":
        undo_manager.undo()
    undo_stack_len = len(undo_manager.undo_stack)
    redo_stack_len = len(undo_manager.redo_stack)
    value = str(text)

    with doc.transaction():
        with pytest.raises(RuntimeError) as excinfo:
            getattr(undo_manager, method)()

    assert str(excinfo.value) == "Cannot acquire transaction"
    # the stacks are left unchanged
    assert len(undo_manager.undo_stack) == undo_stack_len
    assert len(undo_manager.redo_stack) == redo_stack_len
    assert str(text) == value
    assert getattr(undo_manager, method)()
    assert str(text) == ("Hello" if method == "undo" else "Hello, World!")


def test_edit_after_undo_in_transaction():
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    text += "Hello"
    with doc.transaction():
        with pytest.raises(RuntimeError):
            undo_manager.undo()

    text += ", World!"

    # the change is tracked as a new undo step, not as a redo step
    assert len(undo_manager.undo_stack) == 2
    assert len(undo_manager.redo_stack) == 0


@pytest.mark.parametrize("method", ["undo", "redo"])
def test_undo_redo_nothing_in_transaction(method):
    doc = Doc()
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text])

    with doc.transaction():
        done = getattr(undo_manager, method)()

    assert not done


def test_undo_while_another_thread_holds_transaction():
    doc = Doc(allow_multithreading=True)
    doc["text"] = text = Text()
    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    text += "Hello"
    in_transaction = threading.Event()
    done = threading.Event()

    def hold_transaction():
        with doc.new_transaction():
            in_transaction.set()
            done.wait()

    thread = threading.Thread(target=hold_transaction)
    thread.start()
    in_transaction.wait()
    try:
        with pytest.raises(RuntimeError) as excinfo:
            undo_manager.undo()
    finally:
        done.set()
        thread.join()

    assert str(excinfo.value) == "Cannot acquire transaction"
    assert len(undo_manager.undo_stack) == 1
    assert undo_manager.undo()
    assert str(text) == ""


def test_clear_in_transaction():
    # A deadlock can hold the GIL, so enforce the timeout from another process.
    code = dedent(
        """
        import threading

        import pytest
        from pycrdt import Doc, Text, UndoManager

        doc = Doc(allow_multithreading=True)
        doc["text"] = text = Text()
        undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
        with doc.transaction():
            undo_manager.clear()  # nothing to clear
        text += "Hello"

        with doc.transaction():
            with pytest.raises(RuntimeError, match="Cannot acquire transaction"):
                undo_manager.clear()

        errors = []

        def callback(event):
            try:
                undo_manager.clear()
            except RuntimeError as exc:
                errors.append(str(exc))

        sub = text.observe(callback)
        text += ", World!"
        text.unobserve(sub)
        assert errors == ["Cannot acquire transaction"]

        in_transaction = threading.Event()
        done = threading.Event()

        def hold_transaction():
            with doc.new_transaction():
                in_transaction.set()
                done.wait()

        thread = threading.Thread(target=hold_transaction)
        thread.start()
        in_transaction.wait()
        try:
            with pytest.raises(RuntimeError, match="Cannot acquire transaction"):
                undo_manager.clear()
        finally:
            done.set()
            thread.join()

        assert len(undo_manager.undo_stack) == 2
        undo_manager.clear()
        assert len(undo_manager.undo_stack) == 0
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=10)


def test_expand_scope_in_transaction():
    doc = Doc()
    doc["text"] = text = Text()
    doc["array"] = array = Array()

    with doc.transaction():
        with pytest.raises(RuntimeError) as excinfo:
            UndoManager(scopes=[text])
    assert str(excinfo.value) == "Cannot acquire transaction"

    undo_manager = UndoManager(scopes=[text], capture_timeout_millis=0)
    # the document is already tracked, so a shared type of the same document can be added
    with doc.transaction():
        undo_manager.expand_scope(array)
    array.append(0)
    assert undo_manager.undo()
    assert array.to_py() == []


def test_expand_scope_to_second_doc_in_transaction():
    doc0 = Doc()
    doc0["text"] = text0 = Text()
    doc1 = Doc()
    doc1["text"] = text1 = Text()
    undo_manager = UndoManager(scopes=[text0], capture_timeout_millis=0)
    text0 += "first"

    with doc1.transaction():
        with pytest.raises(RuntimeError, match="Cannot acquire transaction"):
            undo_manager.expand_scope(text1)

    assert len(undo_manager.undo_stack) == 1
    assert undo_manager.undo()
    assert str(text0) == ""

    # Failed registration must not prevent retrying once the transaction ends.
    undo_manager.expand_scope(text1)
    text1 += "second"
    with doc1.transaction():
        with pytest.raises(RuntimeError, match="Cannot acquire transaction"):
            undo_manager.undo()
    assert len(undo_manager.undo_stack) == 1
    assert undo_manager.undo()
    assert str(text1) == ""
