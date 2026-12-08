import json
from functools import partial

import pytest
from anyio import TASK_STATUS_IGNORED, Event, create_task_group
from anyio.abc import TaskStatus
from pycrdt import Array, Assoc, Doc, Map, Node, NodeEvent, StickyIndex, Text

pytestmark = pytest.mark.anyio


def callback(events, event):
    events.append(
        dict(
            delta=event.delta,
            path=event.path,
        )
    )


def test_iterate():
    doc = Doc()
    doc["array"] = array = Array([0, 2, 1])
    assert [val for val in array] == [0, 2, 1]


def test_str():
    doc = Doc()
    map2 = Map({"key": "val"})
    array1 = Array([2, 3, map2])
    map1 = Map({"foo": array1})
    array0 = Array([0, 1, None, map1])
    doc["array"] = array0
    assert json.loads(str(array0)) == [
        0,
        1,
        None,
        {"attrs": {"foo": {"children": [2, 3, {"attrs": {"key": "val"}}]}}},
    ]


def test_nested():
    doc = Doc()
    text1 = Text("my_text1")
    array1 = Array([0, "foo", 2])
    text2 = Text("my_text2")
    map1 = Map({"foo": [3, 4, 5], "bar": "hello", "baz": text2})
    array0 = Array([text1, array1, map1])
    doc["array"] = array0
    ref = [
        {"children": list("my_text1")},
        {"children": [0, "foo", 2]},
        {"attrs": {"bar": "hello", "foo": [3, 4, 5], "baz": {"children": list("my_text2")}}},
    ]
    assert json.loads(str(array0)) == ref
    assert isinstance(array0[2], Node)
    baz = array0[2].get_attr("baz")
    assert isinstance(baz, Node)
    assert str(baz) == "my_text2"


def test_array():
    doc = Doc()
    array = Array()
    doc["array"] = array
    events = []

    sub = array.observe(partial(callback, events))
    ref = [
        -1,
        -2,
        "foo",
        10,
        11,
        12,
        3.1,
        False,
        [4, 5.2],
        {"foo": 3, "bar": True, "baz": [6, 7]},
        -3,
        -4,
        -6,
        -7,
    ]
    with doc.transaction():
        array.append("foo")
        array.append(1)
        array.append(2)
        array.append(3)
        array.append(3.1)
        array.append(False)
        array.append([4, 5.2])
        array.append({"foo": 3, "bar": True, "baz": [6, 7]})
        del array[1]
        del array[1:3]
        array[1:1] = [10, 11, 12]
        array = [-1, -2] + array
        array = array + [-3, -4]
        array += [-5]
        array[-1] = -6
        array.extend([-7])

    assert json.loads(str(array)) == ref
    assert len(array) == len(ref)
    assert array[9] == ref[9]
    assert array[1:10:2] == ref[1:10:2]

    assert events == [
        {
            "delta": {"type": "delta", "children": [{"type": "insert", "insert": ref}]},
            "path": [],
        }
    ]

    array.clear()
    assert array.to_py() == []

    events.clear()
    array.unobserve(sub)
    array.append("foo")
    assert events == []


def test_observe():
    doc = Doc()
    array = Array()
    doc["array"] = array

    sub0 = array.observe(lambda x: x)  # noqa: F841
    sub1 = array.observe(lambda x: x)  # noqa: F841
    sub2 = array.observe_deep(lambda x: x)  # noqa: F841
    sub3 = array.observe_deep(lambda x: x)  # noqa: F841

    deep_events = []

    def cb(events):
        deep_events.append(events)

    sid4 = array.observe_deep(cb)
    array.append("bar")
    event = deep_events[0][0]
    assert isinstance(event, NodeEvent)
    assert event.target.children() == ["bar"]
    assert event.delta == {"type": "delta", "children": [{"type": "insert", "insert": ["bar"]}]}
    assert event.path == []
    deep_events.clear()
    array.unobserve(sid4)
    array.append("baz")
    assert deep_events == []


def test_api():
    # pop
    doc = Doc()
    array = Array([1, 2, 3])
    doc["array"] = array
    v = array.pop()
    assert v == 3
    v = array.pop(0)
    assert v == 1
    assert str(array) == "[2]"

    # pop nested
    doc = Doc()
    array = Array([])
    doc["array"] = array
    nested_doc = Doc()
    nested_doc["text"] = Text("text in subdoc")
    array.insert(0, nested_doc)
    assert str(array[0]["text"]) == "text in subdoc"
    v = array.pop()
    assert v is nested_doc
    with pytest.raises(RuntimeError, match="Subdocument is no longer attached"):
        v["text"]
    assert str(array) == "[]"

    nested_text = Text("abc")
    array.insert(0, nested_text)
    v = array.pop()
    assert v == {"name": None, "attrs": {}, "children": list("abc")}
    assert str(array) == "[]"

    nested_array = Array([4, 5, 6])
    array.insert(0, nested_array)
    v = array.pop()
    assert v == {"name": None, "attrs": {}, "children": [4, 5, 6]}
    assert str(array) == "[]"

    nested_map = Map({"x": "y"})
    array.insert(0, nested_map)
    v = array.pop()
    assert v == {"name": None, "attrs": {"x": "y"}, "children": []}
    assert str(array) == "[]"

    # insert
    doc = Doc()
    array = Array([1, 2, 3])
    doc["array"] = array
    array.insert(1, 4)
    assert str(array) == "[1,4,2,3]"

    # slices
    doc = Doc()
    array = Array([i for i in range(10)])
    doc["array"] = array
    with pytest.raises(RuntimeError) as excinfo:
        array[::2] = 1
    assert str(excinfo.value) == "Step not supported"
    with pytest.raises(RuntimeError) as excinfo:
        array[1:2] = 1
    assert str(excinfo.value) == "Start and stop must be equal"
    with pytest.raises(RuntimeError) as excinfo:
        array[-1:-1] = 1
    assert str(excinfo.value) == "Index out of range"
    with pytest.raises(RuntimeError) as excinfo:
        array["a"] = 1
    assert str(excinfo.value) == "Index must be of type integer"
    with pytest.raises(RuntimeError) as excinfo:
        array.pop("a")
    assert str(excinfo.value) == "Index must be of type integer"
    with pytest.raises(IndexError) as excinfo:
        array.pop(len(array))
    assert str(excinfo.value) == "Array index out of range"
    with pytest.raises(RuntimeError) as excinfo:
        del array[::2]
    assert str(excinfo.value) == "Step not supported"
    with pytest.raises(RuntimeError) as excinfo:
        del array[-1:]
    assert str(excinfo.value) == "Negative start not supported"
    with pytest.raises(RuntimeError) as excinfo:
        del array[:-1]
    assert str(excinfo.value) == "Negative stop not supported"
    with pytest.raises(TypeError) as excinfo:
        del array["a"]
    assert str(excinfo.value) == "Array indices must be integers or slices, not str"

    assert [value for value in array] == [value for value in range(10)]
    assert 1 in array

    array = Array([0, 1, 2])
    assert array.to_py() == [0, 1, 2]

    array = Array()
    assert array.to_py() is None


@pytest.mark.parametrize(
    "key",
    [
        slice(-2, None),
        slice(None, -1),
        slice(-4, -1),
        slice(2, 100),
        slice(100, None),
        slice(3, 1),
        slice(None, None, 2),
        slice(None, None, -1),
        slice(4, 0, -2),
    ],
    ids=repr,
)
@pytest.mark.parametrize("ref", [[], [0, 1, 2, 3, 4]], ids=["empty", "nonempty"])
def test_get_slice(key: slice, ref: list[int]):
    doc = Doc()
    doc["array"] = array = Array(ref)

    assert array[key] == ref[key]


@pytest.mark.parametrize("values", [[], [0, 1, 2, 3, 4]], ids=["empty", "nonempty"])
def test_get_slice_zero_step(values: list[int]):
    doc = Doc()
    doc["array"] = array = Array(values)

    with pytest.raises(ValueError, match="slice step cannot be zero"):
        array[::0]

    assert array.to_py() == values


@pytest.mark.parametrize(
    "key",
    [
        slice(2, 100),
        slice(5, None),
        slice(100, None),
        slice(3, 1),
    ],
    ids=repr,
)
@pytest.mark.parametrize("ref", [[], [0, 1, 2, 3, 4]], ids=["empty", "nonempty"])
def test_del_slice_out_of_range(key: slice, ref: list[int]):
    ref = ref.copy()
    doc = Doc()
    doc["array"] = array = Array(ref)

    del array[key]
    del ref[key]
    assert array.to_py() == ref


@pytest.mark.parametrize("action", ["append", "replace"])
@pytest.mark.parametrize(
    "value,exception",
    [(2**63, OverflowError), ([object()], TypeError)],
    ids=["too-large-int", "nested-unsupported"],
)
def test_unsupported_value(action, value, exception):
    doc = Doc()
    doc["array"] = array = Array([0])

    with pytest.raises(exception):
        if action == "append":
            array.append(value)
        else:
            array[0] = value

    assert array.to_py() == [0]


def test_getitem_wrong_type():
    doc = Doc()
    doc["array"] = array = Array([0, 1])

    with pytest.raises(TypeError) as excinfo:
        array["a"]

    assert str(excinfo.value) == "Array indices must be integers or slices, not str"


def test_to_py():
    doc = Doc()
    submap = Map({"foo": "bar"})
    subarray = Array([1, submap])
    doc["array"] = array = Array([0, subarray])
    assert array.to_py() == [
        0,
        {
            "name": None,
            "attrs": {},
            "children": [1, {"name": None, "attrs": {"foo": "bar"}, "children": []}],
        },
    ]


def test_prelim_to_py():
    nested_text = Text("bar")
    nested_items = [nested_text]
    items = [Text("foo"), Array([0]), Map({"key": Array(nested_items)})]
    array = Array(items)

    for _ in range(2):
        assert array.to_py() == ["foo", [0], {"key": ["bar"]}]
    assert isinstance(items[0], Text)
    assert nested_items[0] is nested_text
    doc = Doc()
    doc["array"] = array
    assert all(isinstance(value, Node) for value in array)
    child = array[2].get_attr("key")
    assert isinstance(child, Node)
    assert isinstance(child.get_child(0), Node)
    assert str(child.get_child(0)) == "bar"


async def test_iterate_events():
    doc = Doc()
    array0 = doc.get("array0", type=Array)
    deltas = []
    paths = []
    deltas_deep = []
    paths_deep = []

    async def iterate_events(*, task_status: TaskStatus[None] = TASK_STATUS_IGNORED):
        async with array0.events() as events:
            task_status.started()
            idx = 0
            async for event in events:
                deltas.append(event.delta)
                paths.append(event.path)
                if idx == 1:
                    break
                idx += 1

    async def iterate_events_deep(
        done_event, *, task_status: TaskStatus[None] = TASK_STATUS_IGNORED
    ):
        async with array0.events(deep=True) as events:
            task_status.started()
            async for _events in events:
                for event in _events:
                    deltas_deep.append(event.delta)
                    paths_deep.append(event.path)
                    done_event.set()
                    return

    async with create_task_group() as tg:
        done_event = Event()
        await tg.start(iterate_events)
        array0.append("Hello")
        array1 = Array([", World!"])
        array0.append(array1)
        await tg.start(iterate_events_deep, done_event)
        array1.append("Good")
        await done_event.wait()
        array1.append("bye.")

    # Shared-type event streams detach closed receivers on the next change.
    # Close any remaining senders before discarding the observed array.
    for send_streams in array0._send_streams.values():
        for send_stream in send_streams:
            send_stream.close()

    assert len(deltas) == 2
    assert deltas[0] == {"type": "delta", "children": [{"type": "insert", "insert": ["Hello"]}]}
    assert paths[0] == []
    assert deltas[1] == {
        "type": "delta",
        "children": [
            {"type": "retain", "retain": 1},
            {"type": "insert", "insert": [{"children": [", World!"]}]},
        ],
    }
    assert paths[1] == []
    assert len(deltas_deep) == 1
    assert deltas_deep[0] == {
        "type": "delta",
        "children": [{"type": "retain", "retain": 1}, {"type": "insert", "insert": ["Good"]}],
    }
    assert paths_deep[0] == [1]


@pytest.mark.parametrize("serialize", ["to_json", "encode"])
def test_sticky_index(serialize: str):
    first = ["$", "$", "$"]
    second = ["-", "-", "-", "-", "-", "*", "-", "-"]
    idx = second.index("*")

    doc0 = Doc()
    array0 = doc0.get("array", type=Array)
    array0 += first

    doc1 = Doc()
    array1 = doc1.get("array", type=Array)
    array1 += second

    assert array1[idx] == "*"
    sticky_index = array1.sticky_index(idx, Assoc.AFTER)
    assert sticky_index.assoc == Assoc.AFTER
    if serialize == "to_json":
        data = sticky_index.to_json()
        sticky_index = StickyIndex.from_json(data, array1)
    else:
        data = sticky_index.encode()
        sticky_index = StickyIndex.decode(data, array1)

    doc1.apply_update(doc0.get_update())
    assert array1.to_py() in (first + second, second + first)
    new_idx = sticky_index.get_index()
    assert array1[new_idx] == "*"


def test_sticky_index_in_observer():
    doc = Doc()
    array = doc.get("array", type=Array)
    sticky_indices = []

    def callback(event):
        sticky_indices.append(array.sticky_index(1, Assoc.AFTER))

    sub = array.observe(callback)  # noqa: F841
    array += ["a", "b"]
    array.insert(0, "x")

    assert array[sticky_indices[0].get_index()] == "b"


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
    array = doc.get("array", type=Array)
    array.observe(callback0)
    array.observe(callback1)
    array.observe_deep(callback2)

    with pytest.RaisesGroup(RuntimeError, ValueError, match="Observer callback error") as exc_info:
        array.append(0)

    assert exc_info.group_contains(RuntimeError, match="error1")
    assert exc_info.group_contains(ValueError, match="error2")
    assert set(values) == set(["val2", "val1", "val0"])
