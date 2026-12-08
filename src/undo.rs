use crate::array::Array;
use crate::doc::Doc;
use crate::map::Map;
use crate::node::Node;
use crate::text::Text;
use crate::transaction::{DocumentSlot, ReadTransaction, SubdocLink, Transaction, resolve_doc_mut};
use crate::xml::XmlFragment;
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList};
use std::collections::{BTreeMap, HashSet};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use yrs::lib0::{Decode, Encode};
use yrs::undo::{StackItem as _StackItem, UndoError, UndoManager as _UndoManager, UndoScope};
use yrs::{IdSet as _IdSet, NodeID, Origin, Uuid};

#[pyclass]
#[derive(Clone)]
pub struct IdSet {
    id_set: _IdSet,
}

#[pymethods]
impl IdSet {
    /// Create a new empty IdSet
    #[new]
    pub fn new() -> Self {
        IdSet {
            id_set: _IdSet::new(),
        }
    }

    /// Encode the IdSet to bytes
    pub fn encode(&self) -> Py<PyAny> {
        let encoded = self.id_set.encode_v1();
        Python::attach(|py: Python<'_>| PyBytes::new(py, &encoded).into())
    }

    /// Decode a IdSet from bytes
    #[staticmethod]
    pub fn decode(data: &Bound<'_, PyBytes>) -> PyResult<Self> {
        let bytes: &[u8] = data.as_bytes();
        match _IdSet::decode_v1(bytes) {
            Ok(id_set) => Ok(IdSet { id_set }),
            Err(e) => Err(pyo3::exceptions::PyValueError::new_err(format!(
                "Failed to decode IdSet: {}",
                e
            ))),
        }
    }

    fn __repr__(&self) -> String {
        format!("{:?}", self.id_set)
    }
}

impl IdSet {
    pub fn from(id_set: _IdSet) -> Self {
        IdSet { id_set }
    }

    pub(crate) fn inner(&self) -> &_IdSet {
        &self.id_set
    }
}

static NEXT_UNDO_ORIGIN: AtomicU64 = AtomicU64::new(0);

struct UndoState {
    manager: _UndoManager<PyMeta>,
    docs: BTreeMap<Uuid, Doc>,
    origins: HashSet<Origin>,
    last_change: Option<u64>,
}

pub(crate) struct UndoTracker {
    state: Mutex<UndoState>,
    capture_timeout_millis: u64,
    timestamp: Py<PyAny>,
    origin: i128,
}

impl UndoState {
    fn tracks(&self, txn: &ReadTransaction<'_>) -> bool {
        let origin_matches = txn.origin().map_or_else(
            || self.origins.is_empty(),
            |origin| self.origins.contains(origin),
        );
        origin_matches
            && self.manager.scope(txn.doc().guid()).is_some_and(|scope| {
                txn.changed_parent_types().iter().any(|node| scope.contains_node(&node.id()))
            })
    }

    fn stack(&self, undoing: bool) -> &[_StackItem<PyMeta>] {
        if undoing {
            self.manager.undo_stack()
        } else {
            self.manager.redo_stack()
        }
    }
}

impl UndoTracker {
    fn now(&self, py: Python<'_>) -> Option<u64> {
        self.timestamp.call0(py).and_then(|value| value.extract(py)).ok()
    }

    pub(crate) fn track(&self, txn: &ReadTransaction<'_>) {
        if !txn.has_changes() || !self.state.lock().unwrap().tracks(txn) {
            return;
        }
        // Python clocks can edit a different document tracked by this manager.
        let now = Python::attach(|py| self.now(py));
        let released = {
            let mut state = self.state.lock().unwrap();
            let now = now.or(state.last_change).unwrap_or_default();
            if !state.last_change.is_some_and(|last| {
                last > 0 && now.checked_sub(last)
                    .is_some_and(|elapsed| elapsed < self.capture_timeout_millis)
            }) {
                state.manager.capture();
            }
            // Keep metadata alive until after releasing the mutex. Finalizers may use this manager.
            let released = metadata(state.manager.redo_stack().iter());
            state.manager.track(txn);
            state.last_change = Some(now);
            released
        };
        drop(released);
    }
}

fn metadata<'a>(items: impl Iterator<Item = &'a _StackItem<PyMeta>>) -> Vec<PyMeta> {
    items.filter_map(|item| item.meta().0.as_ref().map(|_| item.meta().clone())).collect()
}

struct NodeScope<'a> {
    guid: &'a Uuid,
    id: &'a NodeID,
}

impl UndoScope for NodeScope<'_> {
    fn doc_guid(&self) -> &Uuid {
        self.guid
    }

    fn node(&self) -> Option<NodeID> {
        Some(self.id.clone())
    }
}

#[pyclass]
pub struct UndoManager {
    tracker: Arc<UndoTracker>,
}

#[pymethods]
impl UndoManager {
    #[new]
    fn new(
        capture_timeout_millis: u64,
        timestamp: Py<PyAny>,
        undo_stack: Vec<StackItem>,
        redo_stack: Vec<StackItem>,
    ) -> Self {
        let mut manager = _UndoManager::new();
        manager.undo_stack_mut().extend(undo_stack.into_iter().map(|item| item.stack_item));
        manager.redo_stack_mut().extend(redo_stack.into_iter().map(|item| item.stack_item));
        // Python origin hashes are machine-sized. Keep manager origins in a distinct range.
        let origin = (1_i128 << 64) + i128::from(NEXT_UNDO_ORIGIN.fetch_add(1, Ordering::Relaxed));
        Self {
            tracker: Arc::new(UndoTracker {
                state: Mutex::new(UndoState {
                    manager,
                    docs: BTreeMap::new(),
                    origins: HashSet::new(),
                    last_change: None,
                }),
                capture_timeout_millis,
                timestamp,
                origin,
            }),
        }
    }

    fn expand_scope_node(&self, doc: &Doc, scope: &Node) -> PyResult<()> {
        self.expand_scope(doc, scope)
    }

    fn expand_scope_text(&self, doc: &Doc, scope: &Text) -> PyResult<()> {
        self.expand_scope(doc, &scope.text)
    }

    fn expand_scope_array(&self, doc: &Doc, scope: &Array) -> PyResult<()> {
        self.expand_scope(doc, &scope.array)
    }

    fn expand_scope_map(&self, doc: &Doc, scope: &Map) -> PyResult<()> {
        self.expand_scope(doc, &scope.map)
    }

    fn expand_scope_xmlfragment(&self, doc: &Doc, scope: &XmlFragment) -> PyResult<()> {
        self.expand_scope(doc, &scope.fragment)
    }

    fn origin(&self) -> i128 {
        self.tracker.origin
    }

    fn include_origin(&self, origin: i128) {
        self.tracker.state.lock().unwrap().origins.insert(origin.into());
    }

    fn exclude_origin(&self, origin: i128) {
        self.tracker.state.lock().unwrap().origins.remove(&origin.into());
    }

    fn can_undo(&self) -> bool {
        self.tracker.state.lock().unwrap().manager.can_undo()
    }

    fn undo(&self, py: Python<'_>) -> PyResult<bool> {
        self.apply(py, true)
    }

    fn can_redo(&self) -> bool {
        self.tracker.state.lock().unwrap().manager.can_redo()
    }

    fn redo(&self, py: Python<'_>) -> PyResult<bool> {
        self.apply(py, false)
    }

    fn clear_all(&self) -> PyResult<()> {
        let mut state = self.tracker.state.lock().unwrap();
        if !state.manager.can_undo() && !state.manager.can_redo() {
            return Ok(());
        }
        // Acquire each document tree once. A parent and its children share the same lease.
        let mut trees = BTreeMap::<usize, (Arc<DocumentSlot>, Vec<Vec<SubdocLink>>)>::new();
        for doc in state.docs.values() {
            let (root, path) = doc.document_path();
            trees
                .entry(Arc::as_ptr(&root) as usize)
                .or_insert_with(|| (root, Vec::new()))
                .1
                .push(path);
        }
        let transactions = trees.into_values().map(|(root, paths)| {
            let txn = Transaction::from_doc(root, Arc::default(), None).map_err(transaction_error)?;
            Ok((txn, paths))
        }).collect::<PyResult<Vec<_>>>()?;
        // Check every path before clearing any stack item.
        for (txn, paths) in &transactions {
            let mut guard = txn.transaction()?;
            let root = guard.as_mut().unwrap().as_mut().doc_mut();
            for path in paths {
                resolve_doc_mut(root, path).map_err(transaction_error)?;
            }
        }
        let released = metadata(state.manager.undo_stack().iter().chain(state.manager.redo_stack()));
        for (txn, paths) in &transactions {
            let mut guard = txn.transaction()?;
            let root = guard.as_mut().unwrap().as_mut().doc_mut();
            for path in paths {
                let doc =
                    resolve_doc_mut(root, path).expect("document paths were checked under the lease");
                state.manager.clear_all(&mut doc.transact_mut());
            }
        }
        // Restored entries can refer to documents that have not been added as scopes.
        state.manager.undo_stack_mut().clear();
        state.manager.redo_stack_mut().clear();
        state.last_change = None;
        drop(state);
        drop(transactions);
        drop(released);
        Ok(())
    }

    fn reset(&self) {
        let mut state = self.tracker.state.lock().unwrap();
        state.manager.capture();
        state.last_change = None;
    }

    fn undo_stack<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        self.stack(py, true)
    }

    fn redo_stack<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        self.stack(py, false)
    }
}

impl UndoManager {
    fn expand_scope(&self, doc: &Doc, scope: &Node) -> PyResult<()> {
        let mut state = self.tracker.state.lock().unwrap();
        let guid = doc.guid_ref();
        if !state.docs.contains_key(guid) {
            doc.track_undo(&self.tracker)?;
            state.docs.insert(guid.clone(), doc.clone());
        }
        state.manager.expand_scope(&NodeScope { guid, id: &scope.id });
        Ok(())
    }

    fn stack<'py>(&self, py: Python<'py>, undoing: bool) -> PyResult<Bound<'py, PyList>> {
        let items = self.tracker.state.lock().unwrap().stack(undoing).iter()
            .cloned().map(StackItem::from).collect::<Vec<_>>();
        PyList::new(py, items)
    }

    fn apply(&self, py: Python<'_>, undoing: bool) -> PyResult<bool> {
        loop {
            let doc = {
                let state = self.tracker.state.lock().unwrap();
                let Some(item) = state.stack(undoing).last() else {
                    return Ok(false);
                };
                state.docs.get(item.doc()).cloned().ok_or_else(|| {
                    PyRuntimeError::new_err("Undo stack item belongs to an untracked document")
                })?
            };
            let mut txn = doc.begin_transaction(Some(self.tracker.origin)).map_err(transaction_error)?;
            let (applied, released) = {
                let mut guard = txn.transaction()?;
                let mut state = self.tracker.state.lock().unwrap();
                let released = metadata(state.stack(undoing).iter());
                let txn = guard.as_mut().unwrap().as_mut();
                let result = if undoing {
                    state.manager.undo(txn)
                } else {
                    state.manager.redo(txn)
                };
                (result, released)
            };
            match applied {
                Ok(Some(item)) => {
                    // Preserve clock callback errors during explicit undo and redo as well.
                    self.tracker.now(py);
                    txn.commit(py)?;
                    drop(txn);
                    drop(item);
                    drop(released);
                    return Ok(true);
                }
                Ok(None) => return Ok(false),
                Err(UndoError::DocMismatch { .. }) => {
                    // Another document may now top the stack, including after ineffective items.
                    drop(txn);
                    drop(released);
                }
                Err(error) => return Err(PyRuntimeError::new_err(error.to_string())),
            }
        }
    }
}

fn transaction_error(_: PyErr) -> PyErr {
    PyRuntimeError::new_err("Cannot acquire transaction")
}

#[pyclass(from_py_object)]
#[derive(Clone)]
pub struct StackItem {
    stack_item: _StackItem<PyMeta>
}

impl StackItem {
    pub(crate) fn from(stack_item: _StackItem<PyMeta>) -> Self {
        StackItem { stack_item }
    }
}

#[pymethods]
impl StackItem {
    /// Create a new StackItem with a document, deletions, insertions, and optional metadata.
    /// Metadata can be any Python object (dict, string, int, etc.).
    #[new]
    #[pyo3(signature = (doc, deletions, insertions, meta=None))]
    pub fn new(doc: Bound<PyAny>, deletions: &IdSet, insertions: &IdSet, meta: Option<Py<PyAny>>) -> PyResult<Self> {
        let _doc = if let Ok(d) = doc.extract::<Doc>() {
            d
        } else if let Ok(attr) = doc.getattr("_doc") {
            attr.extract::<Doc>()?
        } else {
            return Err(PyTypeError::new_err("'doc' must be a Doc or pycrdt.Doc"));
        };
        let stack_item = _StackItem::with_meta(
            _doc.guid_ref().clone(),
            deletions.id_set.clone(),
            insertions.id_set.clone(),
            PyMeta(meta),
        );
        Ok(StackItem { stack_item })
    }

    /// Get the deletions IdSet as a Python property
    #[getter]
    pub fn deletions(&self) -> IdSet {
        IdSet::from(self.stack_item.deletions().clone())
    }

    /// Get the insertions IdSet as a Python property
    #[getter]
    pub fn insertions(&self) -> IdSet {
        IdSet::from(self.stack_item.insertions().clone())
    }

    /// Get the metadata as a Python property
    #[getter]
    pub fn meta(&self) -> Option<Py<PyAny>> {
        self.stack_item.meta().0.as_ref().map(|py_obj| {
            Python::attach(|py| py_obj.clone_ref(py))
        })
    }

    /// Merge two StackItems into one containing union of deletions and insertions
    /// merge_meta is a function that takes (meta_a, meta_b) and returns the merged metadata
    #[staticmethod]
    #[pyo3(signature = (a, b, merge_meta=None))]
    pub fn merge(a: &StackItem, b: &StackItem, merge_meta: Option<Py<PyAny>>) -> PyResult<StackItem> {
        let mut stack_item = a.stack_item.clone();
        let mut error: Option<PyErr> = None;

        stack_item.merge(b.stack_item.clone(), |meta_a, meta_b| {
            if let Some(ref handler) = merge_meta {
                Python::attach(|py| {
                    let args = (
                        meta_a.0.as_ref().map(|m| m.clone_ref(py)),
                        meta_b.0.as_ref().map(|m| m.clone_ref(py))
                    );
                    match handler.call1(py, args) {
                        Ok(result) => {
                            meta_a.0 = Some(result);
                        }
                        Err(e) => {
                            error = Some(e);
                        }
                    }
                })
            }
            // If no handler, keep the first metadata.
        }).map_err(|error| PyValueError::new_err(error.to_string()))?;

        // Check if an error occurred during the merge callback
        if let Some(err) = error {
            return Err(err);
        }

        Ok(StackItem { stack_item })
    }

    /// Support for generic type hints like StackItem[dict]
    #[classmethod]
    fn __class_getitem__(cls: &Bound<'_, pyo3::types::PyType>, _item: &Bound<'_, PyAny>) -> Py<pyo3::types::PyType> {
        // Return the class itself - this is just for type hinting support
        cls.clone().unbind()
    }

    fn __repr__(&self) -> String {
        format!("{0}", self.stack_item)
    }
}


/// Wrapper for Python objects to use as yrs StackItem metadata.
#[derive(Default)]
pub(crate) struct PyMeta(Option<Py<PyAny>>);

unsafe impl Send for PyMeta {}
unsafe impl Sync for PyMeta {}

impl Clone for PyMeta {
    fn clone(&self) -> Self {
        PyMeta(self.0.as_ref().map(|py_obj| {
            Python::attach(|py| py_obj.clone_ref(py))
        }))
    }
}
