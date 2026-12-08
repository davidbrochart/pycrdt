from __future__ import annotations

import pytest
from pycrdt import Array, Doc, Map, Text, TypedArray, TypedDoc, TypedMap


def test_typed_init():
    doc0 = Doc()

    typed_doc0 = TypedDoc(doc0)
    assert typed_doc0._ is doc0

    typed_doc1 = TypedDoc(typed_doc0)
    assert typed_doc1._ is doc0

    array0 = doc0.get("array0", type=Array)
    map0 = doc0.get("map0", type=Map)

    typed_array0 = TypedArray(array0)
    assert typed_array0._ is array0

    typed_array1 = TypedArray(typed_array0)
    assert typed_array1._ is array0

    typed_map0 = TypedMap(map0)
    assert typed_map0._ is map0

    typed_map1 = TypedMap(typed_map0)
    assert typed_map1._ is map0


class MyTypedArray(TypedArray[bool]):
    type: bool


class MyTypedMap0(TypedMap):
    k0: bool


class MyTypedMap1(TypedMap):
    key0: str
    key1: int
    key2: MyTypedMap0
    key3: Array[int]
    key4: str | int


class MySubTypedDoc(TypedDoc):
    my_typed_map: MyTypedMap1


class MyTypedDoc(MySubTypedDoc):
    my_array: MyTypedArray


def test_typed():
    doc = Doc()
    assert MyTypedDoc(doc)._ is doc

    my_typed_doc = MyTypedDoc()
    my_typed_doc.my_typed_map.key0 = "foo"

    with pytest.raises(TypeError) as excinfo:
        my_typed_doc.my_typed_map.key0 = 3
    assert str(excinfo.value) == (
        "Incompatible types in assignment (expression has type "
        "\"<class 'str'>\", variable has type \"<class 'int'>\")"
    )

    my_typed_doc.my_typed_map.key1 = 123
    my_typed_doc.my_typed_map.key2 = MyTypedMap0()
    my_typed_doc.my_typed_map.key2.k0 = False
    my_typed_doc.my_typed_map.key3 = Array([1, 2, 3])
    my_typed_doc.my_typed_map.key4 = "bar"
    assert my_typed_doc.my_typed_map.key4 == "bar"

    with pytest.raises(AttributeError) as excinfo:
        my_typed_doc.my_typed_map.wrong_key = "foo"
    assert str(excinfo.value) == '"<class \'test_typed.MyTypedMap1\'>" has no attribute "wrong_key"'

    with pytest.raises(AttributeError) as excinfo:
        my_typed_doc.my_typed_map.wrong_key
    assert str(excinfo.value) == '"<class \'test_typed.MyTypedMap1\'>" has no attribute "wrong_key"'

    assert len(my_typed_doc.my_array) == 0
    my_typed_doc.my_array.append(True)
    assert len(my_typed_doc.my_array) == 1
    assert my_typed_doc.my_array[0] is True
    my_typed_doc.my_array[0] = False
    assert my_typed_doc.my_array[0] is False
    my_typed_doc.my_array.extend([True])

    update = my_typed_doc._.get_update()

    my_other_doc = Doc()
    my_other_doc.apply_update(update)
    replica = MyTypedDoc(my_other_doc)
    my_map = replica.my_typed_map
    assert my_map.key0 == "foo"
    assert my_map.key1 == 123
    assert my_map.key2.k0 is False
    assert my_map.key3.to_py() == [1, 2, 3]
    my_map.key3.append(4)
    assert replica.my_typed_map.key3.to_py() == [1, 2, 3, 4]
    assert my_map.key4 == "bar"
    assert [replica.my_array[i] for i in range(len(replica.my_array))] == [False, True]


def test_typed_array_nested_map():
    class NestedArray(TypedArray[MyTypedMap0]):
        type: MyTypedMap0

    doc = Doc()
    array = NestedArray(doc.get("items", type=Array))
    array.append(MyTypedMap0())
    array[0].k0 = True
    assert array[0].k0 is True


class NestedArrays(TypedArray[Array[int]]):
    type: Array[int]


class NestedViews(TypedMap):
    arrays: NestedArrays
    mapping: Map
    text: Text


def test_typed_nested_node_views():
    doc = Doc({"root": Map()})
    root = NestedViews(doc.get("root", type=Map))
    root.arrays = NestedArrays()
    root.mapping = Map()
    root.text = Text()

    root.arrays.append(Array([1]))
    root.arrays[0].append(2)
    root.mapping["key"] = "value"
    root.text.insert(0, "hello")

    assert root.arrays[0].to_py() == [1, 2]
    assert root.mapping["key"] == "value"
    assert str(root.text) == "hello"


def test_typed_missing_key():
    my_typed_doc = MyTypedDoc()

    with pytest.raises(AttributeError) as excinfo:
        my_typed_doc.my_typed_map.key0

    assert str(excinfo.value) == '"<class \'test_typed.MyTypedMap1\'>" has no attribute "key0"'
    assert not hasattr(my_typed_doc.my_typed_map, "key0")
    assert getattr(my_typed_doc.my_typed_map, "key2", None) is None


@pytest.mark.parametrize("key", ["key0", "key2"])
def test_typed_missing_key_dictionary_access(key: str):
    my_typed_doc = MyTypedDoc()

    with pytest.raises(KeyError) as excinfo:
        my_typed_doc.my_typed_map._[key]

    assert excinfo.value.args == (key,)


def test_typed_present_none():
    class NullableMap(TypedMap):
        value: str | None

    doc = Doc({"map": Map()})
    typed_map = NullableMap(doc["map"])
    default = object()
    assert getattr(typed_map, "value", default) is default

    typed_map.value = None

    assert hasattr(typed_map, "value")
    assert getattr(typed_map, "value", default) is None
    assert typed_map._["value"] is None
