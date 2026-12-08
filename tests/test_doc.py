import subprocess
import sys
from functools import partial
from textwrap import dedent

import pytest
from anyio import TASK_STATUS_IGNORED, Event, create_task_group, sleep
from anyio.abc import TaskStatus
from pycrdt import Array, Doc, Map, Node, NodeEvent, Text, XmlEvent

pytestmark = pytest.mark.anyio


def callback(events, event):
    events.append(event)


async def async_callback(events, event):
    events.append(event)
    await sleep(0)


def encode_client_id(client_id_bytes):
    client_id_len = len(client_id_bytes)
    b = []
    for i, n in enumerate(client_id_bytes[::-1]):
        j = n << i
        if i != client_id_len - 1:
            j |= 0x80
        b.append(j)
    return bytes(b)


def test_node_round_trips_attributes_children_and_empty_nodes():
    sender = Doc()
    root = sender.get("root", type=Node)
    with sender.transaction():
        root.set_attr("title", "Groceries")
        root.insert(0, "Milk")
        root.set_node_attr("empty")
        paragraph = root.insert_node(1, name="p")
        paragraph.insert_text(0, "Hello")

    receiver = Doc()
    receiver.apply_update(sender.get_update())
    root = receiver["root"]
    assert isinstance(root, Node)
    assert root.get_attr("title") == "Groceries"
    assert root.get_child(0) == "Milk"
    assert root.get_child(1).to_xml() == "<p>Hello</p>"
    empty = root.get_attr("empty")
    assert isinstance(empty, Node)
    assert empty.attrs() == {}
    assert empty.children() == []
    empty.set_attr("key", "value")
    empty.insert(0, "child")
    assert empty.attrs() == {"key": "value"}
    assert empty.children() == ["child"]


def test_node_assigns_fresh_node_by_key():
    doc = Doc()
    root = doc.get("root", type=Node)
    root["metadata"] = metadata = Node()
    metadata["published"] = False

    assert metadata.doc is doc
    assert root["metadata"]["published"] is False
    with pytest.raises(ValueError, match="already attached"):
        root["alias"] = metadata
    with pytest.raises(KeyError):
        root["alias"]

    replica = Doc()
    replica.apply_update(doc.get_update())
    assert replica.get("root", type=Node)["metadata"]["published"] is False


def test_node_event_combines_attribute_and_child_changes():
    doc = Doc()
    node = doc.get("node", type=Node)
    other = doc.get("other", type=Node)
    events = []

    def observe(event):
        assert isinstance(event, NodeEvent)
        assert event.target.get_attr("title") == "Groceries"
        assert event.target.children() == ["Milk"]
        events.append(event)

    subscription = node.observe(observe)
    other.insert(0, "unrelated")
    assert events == []

    with doc.transaction():
        node.set_attr("title", "Groceries")
        node.insert(0, "Milk")

    assert len(events) == 1
    assert events[0].delta == {
        "type": "delta",
        "attrs": {"title": {"type": "insert", "value": "Groceries"}},
        "children": [{"type": "insert", "insert": ["Milk"]}],
    }

    node.unobserve(subscription)
    node.set_attr("title", "Changed")
    assert len(events) == 1


def test_node_observe_deep():
    doc = Doc()
    root = doc.get("root", type=Node)
    child = root.set_node_attr("child")
    events = []
    subscription = root.observe_deep(events.extend)

    child.insert_text(0, "hello")

    [event] = events
    assert XmlEvent is NodeEvent
    assert isinstance(event, XmlEvent)
    assert event.path == ["child"]
    assert str(event).startswith("{target: hello, delta: ")
    root.unobserve(subscription)


def test_node_event_delta_matches_yjs_shape():
    doc = Doc()
    node = doc.get("node", type=Node)
    text = doc.get("node", type=Text)
    deltas = []
    subscription = node.observe(lambda event: deltas.append(event.delta))

    text.insert(0, "abc", {"bold": True})
    text.format(1, 2, {"italic": True})
    node.remove_children(1)
    node.set_attr("key", "first")
    node.set_attr("key", "second")
    node.remove_attr("key")
    with doc.transaction():
        child = node.insert_node(2, name="p")
        child.insert_text(0, "embedded")
    node.set_node_attr("nested", name="q")

    assert deltas == [
        {
            "type": "delta",
            "children": [{"type": "insert", "insert": "abc", "format": {"bold": True}}],
        },
        {
            "type": "delta",
            "children": [
                {"type": "retain", "retain": 1},
                {"type": "retain", "retain": 1, "format": {"italic": True}},
            ],
        },
        {"type": "delta", "children": [{"type": "retain", "retain": 1}, {"delete": 1}]},
        {"type": "delta", "attrs": {"key": {"type": "insert", "value": "first"}}},
        {"type": "delta", "attrs": {"key": {"type": "insert", "value": "second"}}},
        {"type": "delta", "attrs": {"key": {"type": "delete"}}},
        {
            "type": "delta",
            "children": [
                {"type": "retain", "retain": 2},
                {"type": "insert", "insert": [{"name": "p", "children": ["embedded"]}]},
            ],
        },
        {"type": "delta", "attrs": {"nested": {"type": "insert", "value": {"name": "q"}}}},
    ]
    node.unobserve(subscription)


def test_api():
    doc = Doc()

    with pytest.raises(RuntimeError) as excinfo:
        doc[0] = Array()
    assert str(excinfo.value) == "Key must be of type string"

    doc["a0"] = a0 = Array()
    doc["m0"] = m0 = Map()
    doc["t0"] = t0 = Text()
    a1 = doc.get("a1", type=Array)
    m1 = doc.get("m1", type=Map)
    t1 = doc.get("t1", type=Text)
    assert {key for key in doc} == {"a0", "m0", "t0", "a1", "m1", "t1"}
    assert {type(value) for value in doc.values()} == {
        type(value) for value in (a0, m0, t0, a1, m1, t1)
    }
    assert {(key, type(value)) for key, value in doc.items()} == {
        (key, type(value))
        for key, value in (
            ("a0", a0),
            ("m0", m0),
            ("t0", t0),
            ("a1", a1),
            ("m1", m1),
            ("t1", t1),
        )
    }


async def test_subdoc():
    doc0 = Doc()
    map0 = Map()
    doc0["map0"] = map0

    doc1 = Doc()
    map1 = Map()
    doc1["map1"] = map1

    doc2 = Doc()
    array2 = Array()
    doc2["array2"] = array2

    doc0["array0"] = Array(["hello", 1, doc1])
    map0.update({"key0": "val0", "key1": doc2})

    update0 = doc0.get_update()

    remote_doc = Doc()
    events = []
    aevents = []
    sub = remote_doc.observe_subdocs(partial(callback, events))  # noqa: F841
    asub = remote_doc.observe_subdocs(partial(async_callback, aevents))  # noqa: F841
    async with remote_doc.transaction():
        remote_doc.apply_update(update0)
    remote_array0 = Array()
    remote_map0 = Map()
    remote_doc["array0"] = remote_array0
    remote_doc["map0"] = remote_map0

    remote_doc1 = remote_array0[2]
    remote_doc2 = remote_map0["key1"]

    remote_map1 = Map()
    remote_array2 = Array()
    remote_doc1["map1"] = remote_map1
    remote_doc2["array2"] = remote_array2

    map1["foo"] = "bar"

    update1 = doc1.get_update()

    array2 += ["baz", 3]

    update2 = doc2.get_update()

    remote_doc1.apply_update(update1)
    remote_doc2.apply_update(update2)

    assert str(map1) == str(remote_map1)
    assert str(array2) == str(remote_array2)

    assert len(events) == 1
    assert len(aevents) == 1
    event = events[0]
    aevent = aevents[0]
    assert len(event.added) == 2
    assert len(aevent.added) == 2
    assert event.added[0] in (doc1.guid, doc2.guid)
    assert aevent.added[0] in (doc1.guid, doc2.guid)
    assert event.added[1] in (doc1.guid, doc2.guid)
    assert aevent.added[1] in (doc1.guid, doc2.guid)
    assert doc1.guid != doc2.guid
    assert event.removed == []
    assert aevent.removed == []
    assert event.loaded == []
    assert aevent.loaded == []


def test_subdoc_is_always_the_same_object():
    doc = Doc()
    subdoc = Doc()
    doc["map"] = map0 = Map({"subdoc": subdoc})
    doc["array"] = array0 = Array()
    events = []
    sub = array0.observe(partial(callback, events))  # noqa: F841
    array0.append(array_subdoc := Doc())

    assert map0["subdoc"] is subdoc
    assert list(map0.values()) == [subdoc]
    assert array0[0] is array_subdoc
    assert events[0].delta["children"][0]["insert"][0] is array_subdoc
    remote_doc = Doc()
    remote_doc.apply_update(doc.get_update())
    remote_map = remote_doc.get("map", type=Map)
    assert remote_map["subdoc"] is remote_map["subdoc"]
    assert remote_map["subdoc"] is not subdoc


def test_subdocs_with_the_same_guid():
    doc = Doc()
    subdoc0 = Doc(guid="subdoc")
    subdoc1 = Doc(guid="subdoc")
    doc["map"] = map0 = Map({"subdoc0": subdoc0})

    with pytest.raises(ValueError, match="GUID already exists"):
        map0["subdoc1"] = subdoc1
    assert map0["subdoc0"] is subdoc0
    assert "subdoc1" not in map0
    subdoc1.get("text", type=Text).insert(0, "still standalone")


def test_remote_replacement_invalidates_subdocument_handle():
    local = Doc()
    local_map = local.get("map", type=Map)
    original = Doc(guid="child")
    local_map["child"] = original
    remote = Doc()
    remote.apply_update(local.get_update())
    remote_map = remote.get("map", type=Map)
    del remote_map["child"]
    remote_map["child"] = Doc(guid="child")

    local.apply_update(remote.get_update(local.get_state()))
    replacement = local_map["child"]
    assert replacement is not original
    assert replacement.guid == original.guid
    with pytest.raises(RuntimeError, match="no longer attached"):
        original.get_update()
    replacement.get("text", type=Text).insert(0, "new")
    assert str(replacement.get("text", type=Text)) == "new"


def test_subdocument_transaction_can_retry_after_parent_transaction():
    parent = Doc()
    child = Doc(allow_multithreading=True)
    parent.get("map", type=Map)["child"] = child

    with parent.transaction():
        with pytest.raises(RuntimeError, match="Already in a transaction"):
            with child.new_transaction(timeout=0):
                pytest.fail("child acquired its parent's active document")  # pragma: no cover

    with child.new_transaction(timeout=0):
        child.get("text", type=Text).insert(0, "recovered")


def test_node_subdocuments():
    parent = Doc()
    node = parent.get("node", type=Node)
    indexed = Doc()
    named = Doc()
    node.insert(0, indexed)
    node.set_attr("named", named)

    assert node.get_child(0) is indexed
    assert node.get_attr("named") is named
    named.get("text", type=Text).insert(0, "editable")
    assert str(named.get("text", type=Text)) == "editable"


def test_subdoc_transaction_origin():
    doc = Doc()
    doc["map"] = map0 = Map({"subdoc": Doc()})
    origins = []
    subdoc = map0["subdoc"]
    text = subdoc.get("text", type=Text)
    sub = text.observe(lambda event: origins.append(event.transaction.origin))  # noqa: F841

    with subdoc.transaction(origin="origin0"):
        text.insert(0, "a")

    assert origins == ["origin0"]


def test_doc_in_event():
    doc = Doc()
    doc["array"] = array = Array()
    events = []
    sub = array.observe(partial(callback, events))  # noqa: F841
    array.append(Doc())
    assert isinstance(events[0].delta["children"][0]["insert"][0], Doc)


def test_insert_doc_in_transaction():
    # A deadlock can hold the GIL, so enforce the timeout from another process.
    code = dedent(
        """
        import pytest
        from pycrdt import Array, Doc, Map

        doc = Doc()
        array = doc.get("array", type=Array)
        map0 = doc.get("map", type=Map)
        subdoc = Doc()
        message = "Cannot insert a document that has an active transaction"
        with subdoc.transaction():
            with pytest.raises(RuntimeError, match=message):
                array.append(subdoc)
            with pytest.raises(RuntimeError, match=message):
                map0["subdoc"] = subdoc
        with pytest.raises(RuntimeError, match=message):
            array.append(doc)
        with pytest.raises(RuntimeError, match=message):
            map0["doc"] = doc
        array.append(subdoc)
        map0["subdoc"] = Doc()
        assert len(array) == 1
        assert len(map0) == 1
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=10)


def test_transaction_event():
    doc = Doc()
    events = []
    sub = doc.observe(partial(callback, events))  # noqa: F841
    doc["text0"] = Text("Hello, World!")

    remote_doc = Doc()
    for event in events:
        remote_doc.apply_update(event.update)
    events.clear()

    doc.unobserve(sub)
    doc["text1"] = Text("Goodbye!")
    assert len(events) == 0

    remote_text0 = remote_doc.get("text0", type=Text)
    assert str(remote_text0) == "Hello, World!"
    remote_text1 = remote_doc.get("text1", type=Text)
    assert str(remote_text1) == ""


@pytest.mark.parametrize("method", ["observe", "observe_subdocs"])
def test_observe_in_transaction(method):
    doc = Doc()
    events = []
    with doc.transaction():
        with pytest.raises(RuntimeError) as excinfo:
            getattr(doc, method)(partial(callback, events))
    assert str(excinfo.value) == "Cannot observe the document while a transaction is in progress"

    # the document can still be observed once the transaction is over
    sub = getattr(doc, method)(partial(callback, events))  # noqa: F841
    doc["map"] = Map({"subdoc": Doc()})
    assert events


def test_client_id():
    doc0 = Doc()
    doc1 = Doc()
    assert doc0.client_id != doc1.client_id

    client_id_bytes = b"\x01\x02\x03\x04"
    client_id = int.from_bytes(client_id_bytes, byteorder="big")
    doc2 = Doc(client_id=client_id)
    assert doc2.client_id == client_id
    text = Text("Hello, World!")
    doc2["text"] = text
    update = doc2.get_update()

    b = encode_client_id(client_id_bytes)

    assert update[2 : 2 + len(b)] == b


def test_guid():
    guid = "my-document"
    assert Doc(guid=guid).guid == guid


def test_invalid_guid():
    with pytest.raises(ValueError, match="guid must be a string"):
        Doc(guid=1)  # type: ignore[arg-type]


def test_roots():
    remote_doc = Doc(
        {
            "a": Text("foo"),
            "b": Array([5, 2, 8]),
            "c": Map({"k1": 1, "k2": 2}),
        }
    )
    roots = dict(remote_doc)
    assert str(roots["a"]) == "foo"
    assert list(roots["b"]) == [5, 2, 8]
    assert dict(roots["c"]) == {"k1": 1, "k2": 2}

    local_doc = Doc()
    update = remote_doc.get_update()
    local_doc.apply_update(update)
    roots = dict(local_doc)
    assert all(isinstance(root, Node) for root in roots.values())
    assert str(roots["a"]) == "foo"
    assert roots["b"].children() == [5, 2, 8]
    assert roots["c"].attrs() == {"k1": 1, "k2": 2}
    assert str(local_doc.get("a", type=Text)) == "foo"
    assert list(local_doc.get("b", type=Array)) == [5, 2, 8]
    assert dict(local_doc.get("c", type=Map)) == {"k1": 1, "k2": 2}


def test_empty_update():
    doc = Doc()
    doc["text"] = Text()
    events = []
    sub = doc.observe(partial(callback, events))  # noqa: F841

    # this triggers an empty update
    doc["text"]
    # empty updates should not emit an event
    assert not events


def test_not_empty_update():
    doc = Doc()
    doc["text"] = text = Text()
    events = []
    sub = doc.observe(partial(callback, events))  # noqa: F841

    text += "helloo"
    events.clear()
    del text[5]
    assert events


def test_get_update_exception():
    doc = Doc()
    with pytest.raises(ValueError) as excinfo:
        doc.get_update(b"\x12")
    assert str(excinfo.value) == "Cannot decode state"


def test_get_state_and_update_in_observer():
    doc = Doc()
    text = doc.get("text", type=Text)
    states = []
    updates = []

    def callback(event):
        states.append(doc.get_state())
        updates.append(doc.get_update())

    sub = text.observe(callback)  # noqa: F841
    text += "hello"

    assert states == [doc.get_state()]
    remote_doc = Doc()
    remote_doc.apply_update(updates[0])
    assert str(remote_doc.get("text", type=Text)) == "hello"


def test_document_update_emitted_after_reading_update_in_shared_observer():
    doc = Doc()
    text = doc.get("text", type=Text)
    snapshots = []
    updates = []

    def on_text_change(event):
        snapshots.append(doc.get_update())

    def on_document_change(event):
        updates.append(event.update)

    text_sub = text.observe(on_text_change)  # noqa: F841
    doc_sub = doc.observe(on_document_change)  # noqa: F841
    remote_doc = Doc()
    remote_text = remote_doc.get("text", type=Text)

    for index, chunk in enumerate(["hello", " world"], start=1):
        text += chunk
        assert len(snapshots) == index
        assert len(updates) == index
        remote_doc.apply_update(updates[-1])
        assert str(remote_text) == str(text)


def test_apply_update_exception():
    doc = Doc()
    with pytest.raises(ValueError) as excinfo:
        doc.apply_update(b"\xff\xff\xff\xff")
    assert "Cannot decode update" in str(excinfo.value)


def test_invalid_client_id():
    with pytest.raises(ValueError) as excinfo:
        Doc(client_id="not_an_int")
    assert "client_id must be" in str(excinfo.value)


def test_client_id_53_bit_overflow():
    Doc(client_id=2**53 - 1)

    with pytest.raises(ValueError, match="client_id cannot overflow 53 bits"):
        Doc(client_id=2**53)


def test_invalid_skip_gc():
    with pytest.raises(ValueError) as excinfo:
        Doc(skip_gc="not_a_bool")
    assert "skip_gc must be" in str(excinfo.value)


async def test_iterate_events():
    doc = Doc()
    updates = []

    async def iterate_events(done_event, *, task_status: TaskStatus[None] = TASK_STATUS_IGNORED):
        async with doc.events() as events:
            task_status.started()
            idx = 0
            async for event in events:
                updates.append(event.update)
                if idx == 1:
                    done_event.set()
                    return
                idx += 1

    async with create_task_group() as tg:
        done_event = Event()
        await tg.start(iterate_events, done_event)
        text = doc.get("text", type=Text)
        text += "Hello"
        text += ", World!"
        await done_event.wait()
        text += " Goodbye."

    assert len(updates) == 2
    assert updates[0].endswith(b"Hello\x00")
    assert updates[1].endswith(b", World!\x00")


async def test_iterate_events_with_async_transactions():
    doc = Doc()
    updates = []

    async def iterate_events(done_event, *, task_status: TaskStatus[None] = TASK_STATUS_IGNORED):
        async with doc.events(async_transactions=True) as events:
            task_status.started()
            idx = 0
            async for event in events:
                updates.append(event.update)
                if idx == 1:
                    done_event.set()
                    return
                idx += 1

    async with create_task_group() as tg:
        done_event = Event()
        await tg.start(iterate_events, done_event)
        async with doc.transaction():
            text = doc.get("text", type=Text)
        async with doc.transaction():
            text += "Hello"
        async with doc.transaction():
            text += ", World!"
        await done_event.wait()
        async with doc.transaction():
            text += " Goodbye."

    assert len(updates) == 2
    assert updates[0].endswith(b"Hello\x00")
    assert updates[1].endswith(b", World!\x00")


def test_observer_exceptions():
    values = []

    def callback0(event):
        values.append("val0")

    def callback1(event):
        values.append("val1")
        raise RuntimeError("error1")

    def callback2(event):
        values.append("val2")
        raise ValueError("error2")

    doc = Doc()
    text = doc.get("text", type=Text)
    doc.observe(callback0)
    doc.observe(callback1)
    doc.observe(callback2)

    with pytest.RaisesGroup(RuntimeError, ValueError, match="Observer callback error") as exc_info:
        text += "hello"

    assert exc_info.group_contains(RuntimeError, match="error1")
    assert exc_info.group_contains(ValueError, match="error2")
    assert set(values) == {"val0", "val1", "val2"}


async def test_async_observer_exceptions():
    values = []

    def callback0(event):
        values.append("val0")

    async def callback1(event):
        values.append("val1")
        raise RuntimeError("error1")

    async def callback2(event):
        values.append("val2")
        raise ValueError("error2")

    doc = Doc()
    text = doc.get("text", type=Text)
    doc.observe(callback0)
    doc.observe(callback1)
    doc.observe(callback2)

    with pytest.RaisesGroup(RuntimeError, ValueError) as exc_info:
        async with doc.transaction():
            text += "hello"

    assert exc_info.group_contains(RuntimeError, match="error1")
    assert exc_info.group_contains(ValueError, match="error2")
    assert set(values) == set(["val2", "val1", "val0"])
