use crate::doc::{Doc, DocObservers, subscribe_node};
use crate::subscription::Subscription;
use crate::thread_affinity::{CallbackLifetime, CallbackPtr, ThreadAffinity};
use crate::transaction::{DocumentSlot, ReadTransaction, Transaction, WriteTransaction};
use crate::type_conversions::{ToPython, py_to_any};
use pyo3::exceptions::{PyIndexError, PyKeyError, PyRuntimeError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::sync::{Arc, Mutex, Weak};
use yrs::node::{Attrs, Path, PathSegment};
use yrs::{AttrOp, ClientID, Delta, DeltaOptions, ID, In, NodeID, NodeRef, Op, Out, Uuid};

/// A shared node identified independently of the lifetime of a transaction.
#[pyclass]
#[derive(Clone)]
pub struct Node {
    pub(crate) id: NodeID,
    observers: Weak<Mutex<DocObservers>>,
}

impl Node {
    pub(crate) fn with_observers(id: NodeID, observers: Weak<Mutex<DocObservers>>) -> Self {
        Self { id, observers }
    }

    pub(crate) fn related(&self, id: NodeID) -> Self {
        Self::with_observers(id, self.observers.clone())
    }

    pub(crate) fn document(&self) -> PyResult<Arc<DocumentSlot>> {
        self.observers.upgrade()
            .and_then(|observers| observers.lock().unwrap().document.upgrade())
            .ok_or_else(missing_node)
    }

    fn subdoc<'py>(
        &self,
        py: Python<'py>,
        txn: &ReadTransaction<'_>,
        guid: Uuid,
    ) -> PyResult<Bound<'py, PyAny>> {
        let parent = self.document()?;
        let child = txn.subdoc(&guid).ok_or_else(|| {
            PyRuntimeError::new_err("Subdocument is no longer attached")
        })?;
        Ok(Bound::new(py, Doc::from_subdoc(parent, child)?)?.into_any())
    }

    pub(crate) fn value<'py>(
        &self,
        py: Python<'py>,
        txn: &ReadTransaction<'_>,
        value: Out,
    ) -> PyResult<Bound<'py, PyAny>> {
        match value {
            Out::Any(value) => Ok(value.into_py(py)),
            Out::Node(node) => Ok(Bound::new(py, self.related(node.id))?.into_any()),
            Out::Doc(guid) => self.subdoc(py, txn, guid),
        }
    }

    fn from_out(&self, out: Out) -> PyResult<Self> {
        out.node_id()
            .map(|id| self.related(id))
            .ok_or_else(|| PyRuntimeError::new_err("Expected a shared node"))
    }

    pub(crate) fn subscribe(
        &self,
        py: Python<'_>,
        deep: bool,
        f: Py<PyAny>,
    ) -> PyResult<Py<Subscription>> {
        let observers = self.observers.upgrade().ok_or_else(missing_node)?;
        subscribe_node(py, &observers, self.id.clone(), deep, f)
    }

    pub(crate) fn insert_nested(
        &self,
        txn: &Transaction,
        index: u32,
        name: Option<&str>,
        attrs: Option<&Attrs>,
    ) -> PyResult<Self> {
        self.write(txn, |mut node| {
            if index > node.len() {
                return Err(PyIndexError::new_err(index));
            }
            let delta = name.map_or_else(Delta::new, Delta::with_name);
            if let Some(attrs) = attrs {
                let unused = ID::new(ClientID::new(0), u32::MAX);
                let mut id = unused;
                let input = In::Node(Box::new(delta), Some(&mut id));
                node.apply_delta(Delta::new().retain(index).insert_fmt(input, attrs));
                if id == unused {
                    return Err(PyRuntimeError::new_err("Could not insert a shared node"));
                }
                Ok(Self::with_observers(NodeID::Nested(id), self.observers.clone()))
            } else {
                self.from_out(node.insert(index, delta))
            }
        })
    }

    pub(crate) fn read<R>(
        &self,
        txn: &Transaction,
        f: impl FnOnce(NodeRef<&ReadTransaction<'static>>) -> PyResult<R>,
    ) -> PyResult<R> {
        let guard = txn.transaction()?;
        let node = guard
            .as_ref()
            .unwrap()
            .as_ref()
            .node(self.id.clone())
            .ok_or_else(missing_node)?;
        f(node)
    }

    pub(crate) fn write<R>(
        &self,
        txn: &Transaction,
        f: impl FnOnce(NodeRef<&mut WriteTransaction<'static>>) -> PyResult<R>,
    ) -> PyResult<R> {
        let mut guard = txn.transaction()?;
        let node = guard
            .as_mut()
            .unwrap()
            .as_mut()
            .node_mut(self.id.clone())
            .ok_or_else(missing_node)?;
        f(node)
    }
}

fn missing_node() -> PyErr {
    PyRuntimeError::new_err("The shared node is no longer available")
}

#[pymethods]
impl Node {
    fn as_array(&self) -> crate::array::Array {
        crate::array::Array::from_node(self.clone())
    }

    fn as_map(&self) -> crate::map::Map {
        crate::map::Map::from_node(self.clone())
    }

    fn as_text(&self) -> crate::text::Text {
        crate::text::Text::from_node(self.clone())
    }

    fn name(&self, txn: &Transaction) -> PyResult<Option<String>> {
        self.read(txn, |node| Ok(node.name().map(ToString::to_string)))
    }

    fn children<'py>(&self, py: Python<'py>, txn: &Transaction) -> PyResult<Bound<'py, PyList>> {
        self.read(txn, |node| {
            let children = node.iter().map(|value| self.value(py, node.txn(), value)).collect::<PyResult<Vec<_>>>()?;
            PyList::new(py, children)
        })
    }

    fn attrs<'py>(&self, py: Python<'py>, txn: &Transaction) -> PyResult<Bound<'py, PyDict>> {
        self.read(txn, |node| {
            let attrs = PyDict::new(py);
            for (key, value) in node.attrs() {
                attrs.set_item(key, self.value(py, node.txn(), value)?)?;
            }
            Ok(attrs)
        })
    }

    pub(crate) fn get_child<'py>(
        &self,
        py: Python<'py>,
        txn: &Transaction,
        index: u32,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.read(txn, |node| {
            let value = node.get(index).ok_or_else(|| PyIndexError::new_err(index))?;
            self.value(py, node.txn(), value)
        })
    }

    fn get_attr<'py>(
        &self,
        py: Python<'py>,
        txn: &Transaction,
        key: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.read(txn, |node| {
            let value = node.attr(key).ok_or_else(|| PyKeyError::new_err(key.to_owned()))?;
            self.value(py, node.txn(), value)
        })
    }

    pub(crate) fn insert(&self, txn: &Transaction, index: u32, value: &Bound<'_, PyAny>) -> PyResult<()> {
        let value = py_to_any(value)?;
        self.write(txn, |mut node| {
            if index > node.len() {
                return Err(PyIndexError::new_err(index));
            }
            node.insert(index, value);
            Ok(())
        })
    }

    pub(crate) fn insert_doc(&self, txn: &Transaction, index: u32, child: &Doc) -> PyResult<()> {
        let parent = self.document()?;
        self.write(txn, |mut node| {
            if index > node.len() {
                return Err(PyIndexError::new_err(index));
            }
            child.attach(parent, &mut node, |node, child| {
                node.insert(index, child);
            })
        })
    }

    pub(crate) fn insert_text(&self, txn: &Transaction, index: u32, value: &str) -> PyResult<()> {
        self.write(txn, |mut node| {
            if index > node.len() {
                return Err(PyIndexError::new_err(index));
            }
            node.insert_text(index, value);
            Ok(())
        })
    }

    pub(crate) fn remove_children(&self, txn: &Transaction, index: u32, length: u32) -> PyResult<()> {
        self.write(txn, |mut node| {
            if index > node.len() || length > node.len() - index {
                return Err(PyIndexError::new_err(index));
            }
            node.remove(index, length);
            Ok(())
        })
    }

    pub(crate) fn set_attr(&self, txn: &Transaction, key: &str, value: &Bound<'_, PyAny>) -> PyResult<()> {
        let value = py_to_any(value)?;
        self.write(txn, |mut node| {
            node.insert_attr(key, value);
            Ok(())
        })
    }

    pub(crate) fn set_doc_attr(&self, txn: &Transaction, key: &str, child: &Doc) -> PyResult<()> {
        let parent = self.document()?;
        self.write(txn, |mut node| {
            child.attach(parent, &mut node, |node, child| {
                node.insert_attr(key, child);
            })
        })
    }

    fn remove_attr(&self, txn: &Transaction, key: &str) -> PyResult<()> {
        self.write(txn, |mut node| {
            node.remove_attr(key).ok_or_else(|| PyKeyError::new_err(key.to_owned()))?;
            Ok(())
        })
    }

    #[pyo3(signature = (txn, index, name=None))]
    pub(crate) fn insert_node(&self, txn: &Transaction, index: u32, name: Option<&str>) -> PyResult<Self> {
        self.insert_nested(txn, index, name, None)
    }

    #[pyo3(signature = (txn, key, name=None))]
    pub(crate) fn set_node_attr(&self, txn: &Transaction, key: &str, name: Option<&str>) -> PyResult<Self> {
        self.write(txn, |mut node| {
            let delta = name.map_or_else(Delta::new, Delta::with_name);
            self.from_out(node.insert_attr(key, delta))
        })
    }

    pub(crate) fn get_string(&self, txn: &Transaction) -> PyResult<String> {
        self.read(txn, |node| Ok(node.to_string()))
    }

    pub(crate) fn to_xml(&self, txn: &Transaction) -> PyResult<String> {
        self.read(txn, |node| Ok(node.format_xml().to_string()))
    }
}

/// Changes to one shared node in a committed transaction.
#[pyclass]
pub struct NodeEvent {
    target: Py<Node>,
    delta: Py<PyAny>,
    path: Py<PyList>,
    transaction: CallbackPtr<ReadTransaction<'static>>,
    thread: ThreadAffinity,
}

impl NodeEvent {
    pub(crate) fn new(
        py: Python<'_>,
        txn: &ReadTransaction<'_>,
        target: Node,
        path: Path,
        lifetime: CallbackLifetime,
    ) -> PyResult<Self> {
        let delta = event_delta(py, txn, &target, txn.delta(target.id.clone(), false))?;
        let segments = PyList::empty(py);
        for segment in path {
            match segment {
                PathSegment::Key(key) => segments.append(key.as_ref())?,
                PathSegment::Index(index) => segments.append(index)?,
            }
        }
        let source = txn as *const ReadTransaction<'_> as *const ReadTransaction<'static>;
        Ok(Self {
            target: Py::new(py, target)?,
            delta: delta.into_any().unbind(),
            path: segments.unbind(),
            // SAFETY: the reporter invalidates the scope before returning to Yrs.
            transaction: unsafe { CallbackPtr::new(source, lifetime) },
            thread: ThreadAffinity::new(),
        })
    }
}

fn event_delta<'py>(
    py: Python<'py>,
    txn: &ReadTransaction<'_>,
    owner: &Node,
    delta: Delta,
) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    result.set_item("type", "delta")?;
    if let Some(name) = delta.name {
        result.set_item("name", name.as_ref())?;
    }
    if !delta.attrs.is_empty() {
        let attrs = PyDict::new(py);
        for (key, change) in delta.attrs {
            let entry = PyDict::new(py);
            match change {
                AttrOp::Update { value, .. } => {
                    entry.set_item("type", "insert")?;
                    entry.set_item("value", event_value(py, txn, owner, value)?)?;
                }
                AttrOp::Remove { .. } => {
                    entry.set_item("type", "delete")?;
                }
                AttrOp::Modify { delta, .. } => {
                    entry.set_item("type", "modify")?;
                    entry.set_item("value", event_delta(py, txn, owner, *delta)?)?;
                }
            }
            attrs.set_item(key.as_ref(), entry)?;
        }
        result.set_item("attrs", attrs)?;
    }
    if !delta.children.is_empty() {
        let children = PyList::empty(py);
        for change in delta.children {
            let entry = PyDict::new(py);
            let format = match change {
                Op::Retain { len, format, .. } => {
                    entry.set_item("type", "retain")?;
                    entry.set_item("retain", len)?;
                    format
                }
                Op::InsertText { text, format, .. } => {
                    entry.set_item("type", "insert")?;
                    entry.set_item("insert", text)?;
                    format
                }
                Op::Insert { items, format, .. } => {
                    entry.set_item("type", "insert")?;
                    let values = items.into_iter()
                        .map(|value| event_value(py, txn, owner, value))
                        .collect::<PyResult<Vec<_>>>()?;
                    entry.set_item("insert", PyList::new(py, values)?)?;
                    format
                }
                Op::Remove { len, .. } => {
                    entry.set_item("delete", len)?;
                    None
                }
                Op::Modify { delta, format, .. } => {
                    entry.set_item("type", "modify")?;
                    entry.set_item("value", event_delta(py, txn, owner, *delta)?)?;
                    format
                }
            };
            if let Some(format) = format {
                let attrs = PyDict::new(py);
                for (key, value) in *format {
                    attrs.set_item(key.as_ref(), value.into_py(py))?;
                }
                entry.set_item("format", attrs)?;
            }
            children.append(entry)?;
        }
        result.set_item("children", children)?;
    }
    Ok(result)
}

fn event_value<'py>(
    py: Python<'py>,
    txn: &ReadTransaction<'_>,
    owner: &Node,
    value: Out,
) -> PyResult<Bound<'py, PyAny>> {
    let Out::Node(value) = value else {
        return owner.value(py, txn, value);
    };
    let node = txn.node(value.id).ok_or_else(missing_node)?;
    let result = PyDict::new(py);
    if let Some(name) = node.name() {
        result.set_item("name", name.as_ref())?;
    }
    let attrs = PyDict::new(py);
    for (key, value) in node.attrs() {
        attrs.set_item(key, event_value(py, txn, owner, value)?)?;
    }
    if !attrs.is_empty() {
        result.set_item("attrs", attrs)?;
    }
    let children = PyList::empty(py);
    for change in node.delta(&DeltaOptions::default()).children {
        match change {
            Op::InsertText { text, .. } => children.append(text)?,
            Op::Insert { items, .. } => {
                for item in items {
                    children.append(event_value(py, txn, owner, item)?)?;
                }
            }
            _ => {}
        }
    }
    if !children.is_empty() {
        result.set_item("children", children)?;
    }
    Ok(result.into_any())
}

#[pymethods]
impl NodeEvent {
    #[getter]
    fn target(&self, py: Python<'_>) -> Py<Node> {
        self.thread.check();
        self.target.clone_ref(py)
    }

    #[getter]
    fn delta(&self, py: Python<'_>) -> Py<PyAny> {
        self.thread.check();
        self.delta.clone_ref(py)
    }

    #[getter]
    fn path(&self, py: Python<'_>) -> Py<PyList> {
        self.thread.check();
        self.path.clone_ref(py)
    }

    #[getter]
    fn transaction(&self) -> PyResult<Transaction> {
        let _lease = self.transaction.borrow()?;
        Ok(Transaction::borrowed(self.transaction.clone()))
    }
}
