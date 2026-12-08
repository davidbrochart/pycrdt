import json

import pytest
from anyio import TASK_STATUS_IGNORED, Event, create_task_group
from anyio.abc import TaskStatus
from pycrdt import Array, Assoc, Doc, Map, Node, NodeEvent, ReadTransaction, StickyIndex, Text

pytestmark = pytest.mark.anyio

hello = "Hello"
world = ", World"
sir = " Sir"
punct = "!"


def test_iterate():
    doc = Doc()
    doc["text"] = text = Text("abc")
    assert [char for char in text] == ["a", "b", "c"]


def test_str():
    doc1 = Doc()
    text1 = Text()
    doc1["text"] = text1
    with doc1.transaction():
        text1 += hello
        with doc1.transaction():
            text1 += world
        text1 += punct

    assert str(text1) == hello + world + punct

    doc2 = Doc()
    array2 = Array()
    doc2["array"] = array2
    text2 = Text("val")
    map2 = Map({"key": text2})
    array2.append(map2)
    assert json.loads(str(array2)) == [{"attrs": {"key": {"children": list("val")}}}]


def test_api():
    doc = Doc()
    text = Text(hello + punct)

    with pytest.raises(RuntimeError) as excinfo:
        text.integrated
    assert str(excinfo.value) == "Not integrated in a document yet"

    with pytest.raises(RuntimeError) as excinfo:
        text.doc
    assert str(excinfo.value) == "Not integrated in a document yet"

    assert text.is_prelim
    assert text.prelim == hello + punct
    assert not text.is_integrated

    doc["text"] = text
    assert str(text) == hello + punct
    text.insert(len(hello), world)
    assert str(text) == hello + world + punct
    text.clear()
    assert len(text) == 0
    text[:] = hello + world + punct
    assert str(text) == hello + world + punct
    text[len(hello) : len(hello) + len(world)] = sir
    assert str(text) == hello + sir + punct
    # single character replacement
    text[len(text) - 1] = "?"
    assert str(text) == hello + sir + "?"
    # deletion with only an index
    del text[len(text) - 1]
    assert str(text) == hello + sir
    # deletion of an arbitrary range
    del text[len(hello) : len(hello) + len(sir)]
    assert str(text) == hello
    # deletion with start index == range length
    text += str(text)
    del text[len(hello) : 2 * len(hello)]
    assert str(text) == hello
    # deletion with a range of 0
    del text[len(hello) : len(hello)]
    assert str(text) == hello
    assert "".join([char for char in text]) == hello
    assert "el" in text

    with pytest.raises(RuntimeError) as excinfo:
        del text["a"]
    assert str(excinfo.value) == "Index not supported: a"

    with pytest.raises(RuntimeError) as excinfo:
        text["a"] = "b"
    assert str(excinfo.value) == "Index not supported: a"

    with pytest.raises(RuntimeError) as excinfo:
        text[1] = "ab"
    assert str(excinfo.value) == "Single item assigned value must have a length of 1, not 2"


def test_to_py():
    doc = Doc()
    doc["text"] = text = Text(hello)
    assert text.to_py() == hello


def test_prelim():
    text = Text(hello)
    assert text.to_py() == hello


def test_slice():
    doc = Doc()
    doc["text"] = text = Text(hello)

    for i, c in enumerate(hello):
        assert text[i] == c

    with pytest.raises(RuntimeError) as excinfo:
        text[1::2] = "a"
    assert str(excinfo.value) == "Step not supported"

    with pytest.raises(RuntimeError) as excinfo:
        text[-1:] = "a"
    assert str(excinfo.value) == "Negative start not supported"

    with pytest.raises(RuntimeError) as excinfo:
        text[:-1] = "a"
    assert str(excinfo.value) == "Negative stop not supported"


def test_formatting():
    doc = Doc()
    doc["text"] = text = Text("")

    text.insert(0, "hello ")
    assert len(text) == len("hello "), str(text)
    text.insert(len(text), "world", {"bold": True})
    text.insert(len(text), "! I have formatting!", {})
    text.format(len("hello world! "), len("hello world! I have formatting!") + 1, {"font-size": 32})
    text.insert_embed(len(text), b"png blob", {"type": "image"})

    diff = text.diff()

    assert diff == [
        ("hello ", None),
        ("world", {"bold": True}),
        ("! ", None),
        ("I have formatting!", {"font-size": 32}),
        (bytearray(b"png blob"), {"type": "image"}),
    ]


@pytest.mark.parametrize("attrs", [None, {"bold": True}])
def test_shared_array_embed_roundtrip(attrs):
    sender = Doc({"text": Text("ab")})
    text = sender.get("text", type=Text)
    array = Array(["before"])
    text.insert_embed(1, array, attrs)
    array.append("after")
    assert array.to_py() == ["before", "after"]

    receiver = Doc()
    receiver.apply_update(sender.get_update())
    remote = receiver.get("text", type=Text)
    node, formatting = remote.diff()[1]
    assert isinstance(node, Node)
    assert node.children() == ["before", "after"]
    assert formatting == attrs


@pytest.mark.parametrize("attrs", [None, {"bold": True}])
def test_shared_map_embed_roundtrip(attrs):
    sender = Doc({"text": Text("ab")})
    text = sender.get("text", type=Text)
    value = Map({"before": "first"})
    text.insert_embed(1, value, attrs)
    value["after"] = "second"
    assert value.to_py() == {"before": "first", "after": "second"}

    receiver = Doc()
    receiver.apply_update(sender.get_update())
    remote = receiver.get("text", type=Text)
    node, formatting = remote.diff()[1]
    assert isinstance(node, Node)
    assert node.attrs() == {"before": "first", "after": "second"}
    assert formatting == attrs


def test_insert_embed_shared_types():
    doc = Doc()
    doc["text"] = text = Text("XY")

    array0 = Array(["foo", 2])
    text.insert_embed(1, array0, {"kind": "list"})
    map0 = Map({"key": "val"})
    text.insert_embed(1, map0)
    text0 = Text("bar")
    text.insert_embed(1, text0)

    # the returned shared types are integrated, and thus mutable
    array0.append("baz")
    map0["key2"] = 3
    text0 += "!"
    assert array0.to_py() == ["foo", 2, "baz"]
    assert map0.to_py() == {"key": "val", "key2": 3}
    assert str(text0) == "bar!"

    diff = text.diff()
    assert diff[0] == ("X", None)
    assert isinstance(diff[1][0], Node)
    assert isinstance(diff[2][0], Node)
    assert isinstance(diff[3][0], Node)
    assert diff[3][1] == {"kind": "list"}
    assert diff[4] == ("Y", None)


@pytest.mark.parametrize(
    "method,args,exception",
    [
        ("insert_embed", (object(),), TypeError),
        ("insert_embed", ([object()],), TypeError),
        ("insert_embed", ({"key": object()},), TypeError),
        ("insert", ("c", {"bold": object()}), TypeError),
        ("insert", ("c", {"bold": 2**63}), OverflowError),
        ("insert_embed", ("c", {"bold": object()}), TypeError),
    ],
    ids=[
        "unsupported-embed",
        "nested-unsupported-in-list-embed",
        "nested-unsupported-in-dict-embed",
        "unsupported-attribute",
        "too-large-int-attribute",
        "unsupported-embed-attribute",
    ],
)
def test_insert_unsupported_value(method, args, exception):
    doc = Doc()
    doc["text"] = text = Text("ab")

    with pytest.raises(exception):
        getattr(text, method)(1, *args)

    assert text.diff() == [("ab", None)]


def test_format_unsupported_value():
    doc = Doc()
    doc["text"] = text = Text("ab")

    with pytest.raises(TypeError):
        text.format(0, 1, {"bold": object()})

    assert text.diff() == [("ab", None)]


def test_observe():
    doc = Doc()
    doc["text"] = text = Text()
    event = None

    def callback(_event):
        nonlocal event, text
        event = _event
        with pytest.raises(RuntimeError) as excinfo:
            text += world
        assert (
            str(excinfo.value)
            == "Read-only transaction cannot be used to modify document structure"
        )

    sub = text.observe(callback)  # noqa: F841
    text += hello
    assert isinstance(event, NodeEvent)
    assert str(event.target) == "Hello"
    assert event.delta == {
        "type": "delta",
        "children": [{"type": "insert", "insert": "Hello"}],
    }
    assert event.path == []
    assert isinstance(event.transaction, ReadTransaction)


async def test_iterate_events():
    doc = Doc()
    text = doc.get("text", type=Text)
    deltas = []

    async def iterate_events(done_event, *, task_status: TaskStatus[None] = TASK_STATUS_IGNORED):
        async with text.events() as events:
            task_status.started()
            idx = 0
            async for event in events:
                deltas.append(event.delta)
                if idx == 1:
                    done_event.set()
                    return
                idx += 1

    async with create_task_group() as tg:
        done_event = Event()
        await tg.start(iterate_events, done_event)
        text += "Hello"
        text += ", World!"
        await done_event.wait()
        text += " Goodbye."

    assert len(deltas) == 2
    assert deltas[0] == {"type": "delta", "children": [{"type": "insert", "insert": "Hello"}]}
    assert deltas[1] == {
        "type": "delta",
        "children": [{"type": "retain", "retain": 5}, {"type": "insert", "insert": ", World!"}],
    }


def test_observe_deep_text_embed():
    doc = Doc()
    text = doc.get("text", type=Text)
    child = Text("old")
    text.insert_embed(0, child)
    events = []
    subscription = text.observe_deep(events.extend)

    child.insert(0, "new ")

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, NodeEvent)
    assert str(event.target) == "new old"
    assert event.path == [0]
    assert event.delta == {
        "type": "delta",
        "children": [{"type": "insert", "insert": "new "}],
    }
    text.unobserve(subscription)


@pytest.mark.parametrize("serialize", ["to_json", "encode"])
def test_sticky_index(serialize: str):
    first = "$$$"
    second = "-----*--"
    idx = second.index("*")

    doc0 = Doc()
    text0 = doc0.get("text", type=Text)
    text0 += first

    doc1 = Doc()
    text1 = doc1.get("text", type=Text)
    text1 += second

    assert text1[idx] == "*"
    sticky_index = text1.sticky_index(idx, Assoc.AFTER)
    assert sticky_index.assoc == Assoc.AFTER
    if serialize == "to_json":
        data = sticky_index.to_json()
        sticky_index = StickyIndex.from_json(data, text1)
    else:
        data = sticky_index.encode()
        sticky_index = StickyIndex.decode(data, text1)

    doc1.apply_update(doc0.get_update())
    assert str(text1) in (first + second, second + first)
    new_idx = sticky_index.get_index()
    assert text1[new_idx] == "*"


def test_sticky_index_in_observer():
    doc = Doc()
    text = doc.get("text", type=Text)
    sticky_indices = []

    def callback(event):
        sticky_indices.append(text.sticky_index(1, Assoc.AFTER))

    sub = text.observe(callback)  # noqa: F841
    text += "ab"
    text.insert(0, "x")

    assert text[sticky_indices[0].get_index()] == "b"


def test_sticky_index_transaction():
    doc = Doc()
    text = doc.get("text", type=Text)
    sticky_index = text.sticky_index(0, Assoc.BEFORE)
    data = sticky_index.to_json()
    sticky_index = StickyIndex.from_json(data)

    with pytest.raises(RuntimeError) as excinfo:
        sticky_index.get_index()

    assert str(excinfo.value) == "No transaction available"

    with doc.transaction() as txn:
        idx = sticky_index.get_index(txn)

    assert idx == 0
