import pytest
from pycrdt import Array, Doc, Map, Node, NodeEvent, Text, XmlElement, XmlFragment, XmlText


def test_plain_text():
    doc1 = Doc()
    frag = XmlFragment()
    doc1["test"] = frag
    with doc1.transaction():
        frag.children.append("Hello")
        with doc1.transaction():
            frag.children.append(", World")
        frag.children.append("!")

    assert str(frag) == "Hello, World!"


def test_xml_node_roundtrip():
    sender = Doc({"xml": XmlFragment([XmlElement("p", {"class": "intro"}, [XmlText("Hello")])])})
    receiver = Doc()
    receiver.apply_update(sender.get_update())

    root = receiver.get("xml", type=XmlFragment)
    assert str(root) == '<p class="intro">Hello</p>'
    child = root.children[0]
    assert isinstance(child, XmlElement)
    assert child.tag == "p"
    assert child.attributes["class"] == "intro"
    assert isinstance(child.children[0], XmlText)
    assert child.children[0].parent == child


def test_api():
    doc = Doc()
    frag = XmlFragment(
        [
            XmlText("Hello "),
            XmlElement("em", {"class": "bold"}, [XmlText("World")]),
            XmlText("!"),
        ]
    )

    with pytest.raises(RuntimeError) as excinfo:
        frag.integrated
    assert str(excinfo.value) == "Not integrated in a document yet"

    with pytest.raises(RuntimeError) as excinfo:
        frag.doc
    assert str(excinfo.value) == "Not integrated in a document yet"

    with pytest.raises(ValueError):
        frag.to_py()

    doc["test"] = frag
    assert frag.parent is None
    assert str(frag) == 'Hello <em class="bold">World</em>!'
    assert len(frag.children) == 3
    assert str(frag.children[0]) == "Hello "
    assert str(frag.children[1]) == '<em class="bold">World</em>'
    assert str(frag.children[2]) == "!"
    assert list(frag.children) == [frag.children[0], frag.children[1], frag.children[2]]
    assert frag.children[0].parent == frag
    assert hash(frag.children[0].parent) == hash(frag)
    assert frag != object()

    frag.children.insert(1, XmlElement("strong", None, ["wonderful"]))
    frag.children.insert(2, " ")
    assert str(frag) == 'Hello <strong>wonderful</strong> <em class="bold">World</em>!'
    assert len(frag.children) == 5

    el = frag.children[3]
    assert el.tag == "em"
    assert len(el.attributes) == 1
    assert el.attributes.get("class") == "bold"
    assert el.attributes["class"] == "bold"
    assert "class" in el.attributes
    assert el.attributes.get("non-existent") is None
    assert "non-existent" not in el.attributes
    with pytest.raises(KeyError):
        el.attributes["non-existent"]
    assert list(el.attributes) == [("class", "bold")]

    del frag.children[2]
    del frag.children[1]
    assert str(frag) == 'Hello <em class="bold">World</em>!'


def test_text():
    text = XmlText("Hello")
    assert text.to_py() == "Hello"

    doc = Doc()

    with pytest.raises(ValueError):
        doc["test"] = XmlText("test")

    doc["test"] = XmlFragment([text])

    assert str(text) == "Hello"
    assert text.to_py() == "Hello"
    assert len(text) == len("Hello")

    text.clear()
    assert str(text) == ""

    text += "Goodbye"
    assert str(text) == "Goodbye"

    text.insert(1, " ")
    assert str(text) == "G oodbye"
    del text[1]
    assert str(text) == "Goodbye"

    text.insert(1, "  ")
    del text[1:3]
    assert str(text) == "Goodbye"

    assert text.diff() == [("Goodbye", None)]
    text.format(1, 3, {"bold": True})
    assert text.diff() == [
        ("G", None),
        ("oo", {"bold": True}),
        ("dbye", None),
    ]

    text.insert_embed(0, b"PNG!", {"type": "image"})
    assert text.diff() == [
        (b"PNG!", {"type": "image"}),
        ("G", None),
        ("oo", {"bold": True}),
        ("dbye", None),
    ]

    text.insert(len(text), " World!", {"href": "some-url"})
    assert text.diff() == [
        (b"PNG!", {"type": "image"}),
        ("G", None),
        ("oo", {"bold": True}),
        ("dbye", None),
        (" World!", {"href": "some-url"}),
    ]

    del text[0]
    assert text.diff() == [
        ("G", None),
        ("oo", {"bold": True}),
        ("dbye", None),
        (" World!", {"href": "some-url"}),
    ]

    del text[0:3]
    assert text.diff() == [
        ("dbye", None),
        (" World!", {"href": "some-url"}),
    ]

    array0 = Array(["foo", 2])
    text.insert_embed(0, array0)
    map0 = Map({"key": "val"})
    text.insert_embed(0, map0)
    text0 = Text("bar")
    text.insert_embed(0, text0)
    diff = text.diff()
    assert all(isinstance(value, Node) for value, _ in diff[:3])
    assert str(diff[0][0]) == "bar"
    assert diff[1][0].attrs() == {"key": "val"}
    assert diff[2][0].children() == ["foo", 2]
    assert diff[3:] == [
        ("dbye", None),
        (" World!", {"href": "some-url"}),
    ]

    with pytest.raises(RuntimeError):
        del text[0:5:2]
    with pytest.raises(RuntimeError):
        del text[-1:5]
    with pytest.raises(RuntimeError):
        del text[1:-1]
    with pytest.raises(TypeError):
        del text["invalid"]

    doc["test2"] = XmlFragment([XmlText()])


def test_xmltext_embed_in_xmltext():
    doc = Doc()
    doc["root"] = XmlFragment()
    root = doc["root"]

    parent = XmlText()
    root.children.insert(0, parent)
    parent.attributes["__type"] = "table"

    child = XmlText()
    parent.insert_embed(0, child)
    child.attributes["__type"] = "tablerow"

    grandchild = XmlText()
    child.insert_embed(0, grandchild)
    grandchild.attributes["__type"] = "tablecell"
    grandchild.insert(0, "cell content")

    assert parent.attributes["__type"] == "table"
    assert child.attributes["__type"] == "tablerow"
    assert grandchild.attributes["__type"] == "tablecell"
    assert grandchild.to_py() == "cell content"


def test_xmlelement_embed_in_xmltext():
    doc = Doc()
    doc["root"] = XmlFragment()
    root = doc["root"]

    para = XmlText()
    root.children.insert(0, para)
    para.attributes["__type"] = "paragraph"

    mention = XmlElement("mention-tag")
    para.insert_embed(0, mention)
    mention.attributes["__type"] = "resource-mention"
    mention.attributes["__resource"] = {"resource_id": "abc", "resource_type": "entity"}

    assert para.attributes["__type"] == "paragraph"
    assert mention.attributes["__type"] == "resource-mention"
    assert mention.attributes["__resource"] == {"resource_id": "abc", "resource_type": "entity"}
    assert mention.tag == "mention-tag"


def test_element_with_any_attribute():
    doc = Doc()

    doc["test"] = frag = XmlFragment()
    el = XmlElement("div")
    frag.children.append(el)
    el.attributes["class"] = {"a": True}
    assert el.attributes["class"] == {"a": True}
    assert list(el.attributes) == [("class", {"a": True})]
    assert len(el.attributes) == 1


@pytest.mark.parametrize(
    "value,exception",
    [(object(), TypeError), ([object()], TypeError), (2**63, OverflowError)],
    ids=["unsupported", "nested-unsupported", "too-large-int"],
)
def test_element_with_unsupported_attribute(value, exception):
    doc = Doc()
    doc["test"] = frag = XmlFragment()
    el = XmlElement("div")
    frag.children.append(el)

    with pytest.raises(exception):
        el.attributes["class"] = value

    assert "class" not in el.attributes


@pytest.mark.parametrize(
    "value,attrs,exception",
    [
        (object(), None, TypeError),
        ([object()], None, TypeError),
        ("c", {"bold": object()}, TypeError),
    ],
    ids=["unsupported-embed", "nested-unsupported-embed", "unsupported-attribute"],
)
def test_text_insert_unsupported_embed(value, attrs, exception):
    doc = Doc()
    doc["test"] = frag = XmlFragment()
    text = XmlText("ab")
    frag.children.append(text)

    with pytest.raises(exception):
        text.insert_embed(1, value, attrs)

    assert text.diff() == [("ab", None)]


def test_element():
    doc = Doc()

    with pytest.raises(ValueError):
        doc["test"] = XmlElement("test")

    with pytest.raises(ValueError):
        XmlElement()

    doc["test"] = frag = XmlFragment()

    el = XmlElement("div", {"class": "test"})
    frag.children.append(el)
    assert str(el) == '<div class="test"></div>'

    el = XmlElement("div", [("class", "test")])
    frag.children.append(el)
    assert str(el) == '<div class="test"></div>'

    el = XmlElement("div", None, [XmlText("Test")])
    frag.children.append(el)
    assert str(el) == "<div>Test</div>"

    el = XmlElement("div")
    frag.children.append(el)
    assert str(el) == "<div></div>"

    with pytest.raises(ValueError):
        el.to_py()

    el.attributes["class"] = "test"
    assert str(el) == '<div class="test"></div>'
    assert "class" in el.attributes
    assert el.attributes["class"] == "test"
    assert el.attributes.get("class") == "test"
    assert len(el.attributes) == 1
    assert list(el.attributes) == [("class", "test")]

    del el.attributes["class"]
    assert str(el) == "<div></div>"
    assert "class" not in el.attributes
    assert el.attributes.get("class") is None
    assert len(el.attributes) == 0
    assert list(el.attributes) == []

    node = XmlText("Hello")
    el.children.append(node)
    assert str(el) == "<div>Hello</div>"
    assert len(el.children) == 1
    assert str(el.children[0]) == "Hello"
    assert list(el.children) == [node]

    el.children[0] = XmlText("Goodbye")
    assert str(el) == "<div>Goodbye</div>"

    del el.children[0]
    assert str(el) == "<div></div>"

    el.children.append(XmlElement("foo"))
    el.children.append(XmlElement("bar"))
    el.children.append(XmlElement("baz"))
    assert str(el) == "<div><foo></foo><bar></bar><baz></baz></div>"

    del el.children[0:2]
    assert str(el) == "<div><baz></baz></div>"

    with pytest.raises(TypeError):
        del el.children["invalid"]
    with pytest.raises(IndexError):
        el.children[1]

    text = XmlText("foo")
    el.children.insert(0, text)
    assert str(el) == "<div>foo<baz></baz></div>"

    el2 = XmlElement("bar")
    el.children.insert(1, el2)
    assert str(el) == "<div>foo<bar></bar><baz></baz></div>"

    with pytest.raises(IndexError):
        el.children.insert(10, "test")
    with pytest.raises(ValueError):
        el.children.append(text)
    with pytest.raises(ValueError):
        el.children.append(el2)
    with pytest.raises(TypeError):
        el.children.append(object())


def test_observe():
    doc = Doc()
    doc["test"] = fragment = XmlFragment(["Hello world!"])
    events = []

    def callback(event):
        nonlocal fragment
        assert list(fragment.children) == [fragment.children[0], fragment.children[1]]
        with pytest.raises(RuntimeError) as excinfo:
            fragment.children.append("text")
        assert (
            str(excinfo.value)
            == "Read-only transaction cannot be used to modify document structure"
        )
        events.append(event)

    sub = fragment.observe_deep(callback)  # noqa: F841

    fragment.children.append(XmlElement("em", None, ["This is a test"]))
    assert len(events) == 1
    assert len(events[0]) == 1
    event = events[0][0]
    assert isinstance(event, NodeEvent)
    assert event.target.to_xml() == "Hello world!<em>This is a test</em>"
    assert event.path == []
    assert event.delta == {
        "type": "delta",
        "children": [
            {"type": "retain", "retain": 1},
            {
                "type": "insert",
                "insert": [{"name": "em", "children": [{"children": ["This is a test"]}]}],
            },
        ],
    }

    events.clear()
    fragment.children[0].format(1, 3, {"bold": True})

    assert len(events) == 1
    assert len(events[0]) == 1
    event = events[0][0]
    assert event.target.to_xml() == "H<bold>el</bold>lo world!"
    assert event.path == [0]
    assert event.delta == {
        "type": "delta",
        "children": [
            {"type": "retain", "retain": 1},
            {"type": "retain", "retain": 2, "format": {"bold": True}},
        ],
    }


def test_xml_in_array():
    doc = Doc()
    array = doc.get("testmap", type=Array)
    frag = XmlFragment()
    array.append(frag)
    frag.children.append("Test XML!")

    assert len(array) == 1
    assert array[0].to_xml() == "Test XML!"

    with pytest.raises(TypeError):
        array.append(XmlText())
    with pytest.raises(TypeError):
        array.append(XmlElement("a"))
    assert len(array) == 1


def test_xml_in_map():
    doc = Doc()
    map = doc.get("testmap", type=Map)
    frag = map["testxml"] = XmlFragment()
    frag.children.append("Test XML!")

    assert len(map) == 1
    assert "testxml" in map
    assert map["testxml"].to_xml() == "Test XML!"

    with pytest.raises(TypeError):
        map["testtext"] = XmlText()
    with pytest.raises(TypeError):
        map["testel"] = XmlElement("a")
    assert len(map) == 1


@pytest.fixture(params=[False, True], ids=["fragment", "element"])
def xml_parent(request):
    doc = Doc()
    root = XmlFragment()
    doc["root"] = root
    if request.param:
        parent = XmlElement("div")
        root.children.append(parent)
        return parent
    return root


def test_children_iteration_empty(xml_parent):
    assert list(xml_parent.children) == []


def test_children_iteration_mixed_and_nested(xml_parent):
    text = XmlText("before")
    nested_text = XmlText("inside")
    element = XmlElement("p", contents=[nested_text])
    trailing_text = XmlText("after")
    expected = [text, element, trailing_text]
    for child in expected:
        xml_parent.children.append(child)

    assert list(xml_parent.children) == expected
    assert list(element.children) == [nested_text]


def test_children_iteration_skips_deleted_nodes(xml_parent):
    children = [XmlText(str(index)) for index in range(5)]
    for child in children:
        xml_parent.children.append(child)
    del xml_parent.children[4]
    del xml_parent.children[2]
    del xml_parent.children[0]

    assert list(xml_parent.children) == [children[1], children[3]]


def test_children_iteration_snapshots_membership(xml_parent):
    empty_iterator = iter(xml_parent.children)
    first = XmlText("first")
    second = XmlElement("p")
    xml_parent.children.append(first)
    xml_parent.children.append(second)
    iterator = iter(xml_parent.children)

    del xml_parent.children[0]
    third = XmlText("third")
    xml_parent.children.append(third)

    assert list(empty_iterator) == []
    assert list(iterator) == [first, second]
    assert list(xml_parent.children) == [second, third]


@pytest.mark.parametrize("children", [[], ["a", "b"]], ids=["empty", "nonempty"])
def test_children_delete_out_of_range(xml_parent, children):
    for child in children:
        xml_parent.children.append(child)

    with pytest.raises(IndexError):
        del xml_parent.children[len(children)]

    assert [str(child) for child in xml_parent.children] == children


@pytest.mark.parametrize(
    "key",
    [
        slice(None),
        slice(0, 5),
        slice(1, 5),
        slice(2, None),
        slice(5, None),
        slice(5, 10),
        slice(2, 1),
    ],
    ids=repr,
)
@pytest.mark.parametrize("children", [[], ["a", "b"]], ids=["empty", "nonempty"])
def test_children_delete_slice_out_of_range(xml_parent, key, children):
    ref = children.copy()
    for child in ref:
        xml_parent.children.append(child)

    del xml_parent.children[key]
    del ref[key]

    assert [str(child) for child in xml_parent.children] == ref


@pytest.mark.parametrize("node_type", [XmlText, XmlElement])
def test_deleted_child_identity(xml_parent, node_type):
    node = node_type("content")
    xml_parent.children.append(node)
    alias = xml_parent.children[0]
    original_hash = hash(node)
    assert alias == node
    assert hash(alias) == original_hash

    del xml_parent.children[0]
    for index in range(20):
        xml_parent.children.append(XmlText(str(index)))

    assert alias == node
    assert hash(node) == original_hash
    assert hash(alias) == original_hash
    assert node != xml_parent.children[0]


@pytest.mark.parametrize(
    "index,get_value,exception",
    [
        (0, lambda children: 123, TypeError),
        (0, lambda children: children[1], ValueError),
        (2, lambda children: "c", IndexError),
    ],
    ids=["unsupported", "integrated", "out-of-range"],
)
def test_children_replace_failure(xml_parent, index, get_value, exception):
    xml_parent.children.append("a")
    xml_parent.children.append("b")
    value = get_value(xml_parent.children)

    with pytest.raises(exception):
        xml_parent.children[index] = value

    assert [str(child) for child in xml_parent.children] == ["a", "b"]


@pytest.mark.parametrize(
    "make_value",
    [lambda: "c", lambda: XmlText("c"), lambda: XmlElement("p", contents=[XmlText("c")])],
    ids=["str", "text", "element"],
)
def test_children_replace_last(xml_parent, make_value):
    first = xml_parent.children.append("a")
    old_last = xml_parent.children.append("b")
    value = make_value()

    xml_parent.children[1] = value

    assert len(xml_parent.children) == 2
    assert xml_parent.children[0] == first
    assert str(xml_parent.children[0]) == "a"
    assert str(xml_parent.children[1]) == str(value)
    assert xml_parent.children[1] != old_last
    if not isinstance(value, str):
        assert xml_parent.children[1] == value
