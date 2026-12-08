from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any, Callable, get_origin

from ._base import (
    BaseDoc,
    BaseEvent,
    BaseType,
    base_types,
    event_types,
    observe_callback,
    observe_deep_callback,
)
from ._pycrdt import Node as _Node
from ._pycrdt import NodeEvent as _NodeEvent
from ._pycrdt import Subscription

if TYPE_CHECKING:
    from ._doc import Doc


class Node(BaseType):
    """A shared node with named attributes and ordered children."""

    def __init__(self, *, _doc: Doc | None = None, _integrated: _Node | None = None) -> None:
        super().__init__(_doc=_doc, _integrated=_integrated)

    def _init(self, value: None) -> None:
        pass

    def _as_type(self, annotation: Any) -> BaseType:
        from ._array import Array
        from ._map import Map
        from ._text import Text

        view_type = get_origin(annotation) or annotation
        if view_type is Array:
            return Array(_doc=self.doc, _integrated=self.integrated.as_array())
        if view_type is Map:
            return Map(_doc=self.doc, _integrated=self.integrated.as_map())
        if view_type is Text:
            return Text(_doc=self.doc, _integrated=self.integrated.as_text())
        return self

    def _get_or_insert(self, name: str, doc: Doc) -> _Node:
        assert doc._txn is not None and doc._txn._txn is not None
        return doc._doc.get_or_insert_node(doc._txn._txn, name)

    @property
    def name(self) -> str | None:
        """Return the node's name, if it has one."""
        with self.doc.transaction() as txn:
            return self.integrated.name(txn._txn)

    def get_child(self, index: int) -> Any:
        """Return the child at an index."""
        with self.doc.transaction() as txn:
            return self._maybe_as_type_or_doc(self.integrated.get_child(txn._txn, index))

    def get_attr(self, key: str) -> Any:
        """Return the value of a named attribute."""
        with self.doc.transaction() as txn:
            return self._maybe_as_type_or_doc(self.integrated.get_attr(txn._txn, key))

    def __getitem__(self, key: str) -> Any:
        return self.get_attr(key)

    def __setitem__(self, key: str, value: Any) -> None:
        self.set_attr(key, value)

    def children(self) -> list[Any]:
        """Return a snapshot of the ordered children."""
        with self.doc.transaction() as txn:
            children = self.integrated.children(txn._txn)
            return [self._maybe_as_type_or_doc(child) for child in children]

    def attrs(self) -> dict[str, Any]:
        """Return a snapshot of the named attributes."""
        with self.doc.transaction() as txn:
            attrs = self.integrated.attrs(txn._txn)
            return {key: self._maybe_as_type_or_doc(value) for key, value in attrs.items()}

    def insert(self, index: int, value: Any) -> None:
        """Insert a value or subdocument as one child."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            if isinstance(value, BaseDoc):
                self.integrated.insert_doc(txn._txn, index, value._doc)
                self.doc._add_subdoc(value)
            else:
                self.integrated.insert(txn._txn, index, value)

    def insert_text(self, index: int, value: str) -> None:
        """Insert text at an index."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            self.integrated.insert_text(txn._txn, index, value)

    def remove_children(self, index: int, length: int = 1) -> None:
        """Remove a range of ordered children."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            self.integrated.remove_children(txn._txn, index, length)

    def set_attr(self, key: str, value: Any) -> None:
        """Set a named attribute to a value, a subdocument, or a fresh Node."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            if isinstance(value, BaseDoc):
                self.integrated.set_doc_attr(txn._txn, key, value._doc)
                self.doc._add_subdoc(value)
            elif isinstance(value, Node):
                if value.is_integrated:
                    raise ValueError("The node is already attached")
                child = self.integrated.set_node_attr(txn._txn, key)
                value._integrate(self.doc, child)
            else:
                self.integrated.set_attr(txn._txn, key, value)

    def remove_attr(self, key: str) -> None:
        """Remove a named attribute."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            self.integrated.remove_attr(txn._txn, key)

    def insert_node(self, index: int, *, name: str | None = None) -> Node:
        """Insert and return a nested node in the ordered children."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            child = self.integrated.insert_node(txn._txn, index, name)
            return Node(_doc=self.doc, _integrated=child)

    def set_node_attr(self, key: str, *, name: str | None = None) -> Node:
        """Set a named attribute to a new shared node and return it."""
        with self.doc.transaction() as txn:
            self._forbid_read_transaction(txn)
            child = self.integrated.set_node_attr(txn._txn, key, name)
            return Node(_doc=self.doc, _integrated=child)

    def to_py(self) -> dict[str, Any]:
        """Return plain Python representations of the node's attributes and children."""
        with self.doc.transaction():
            return {
                "name": self.name,
                "attrs": {
                    key: value.to_py() if isinstance(value, Node) else value
                    for key, value in self.attrs().items()
                },
                "children": [
                    value.to_py() if isinstance(value, Node) else value for value in self.children()
                ],
            }

    def observe(self, callback: Callable[[NodeEvent], None]) -> Subscription:
        """Subscribe to direct changes to this node."""
        observer = partial(observe_callback, callback, self.doc)
        subscription = self.doc._doc.observe_node(self.integrated, observer)
        self.doc._subscriptions.append(subscription)
        return subscription

    def observe_deep(self, callback: Callable[[list[BaseEvent]], None]) -> Subscription:
        """Subscribe to changes to this node and its nested nodes."""
        observer = partial(observe_deep_callback, callback, self.doc)
        subscription = self.doc._doc.observe_node_deep(self.integrated, observer)
        self.doc._subscriptions.append(subscription)
        return subscription

    def to_xml(self) -> str:
        """Render named elements, attributes, and text as XML markup."""
        with self.doc.transaction() as txn:
            return self.integrated.to_xml(txn._txn)

    def __str__(self) -> str:
        with self.doc.transaction() as txn:
            return self.integrated.get_string(txn._txn)


class NodeEvent(BaseEvent):
    """A node change with a delta in the Yjs v14 serialized shape."""

    __slots__ = ("target", "delta", "path")
    target: Node
    delta: dict[str, Any]
    path: list[int | str]


base_types[_Node] = Node
event_types[_NodeEvent] = NodeEvent
