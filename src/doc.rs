use crate::thread_affinity::{CallbackPtr, CallbackScope, CallbackLifetime, ThreadAffinity};
use pyo3::prelude::*;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::types::{PyBool, PyBytes, PyDict, PyInt, PyList, PyString};
use std::collections::{BTreeMap, HashSet};
use std::sync::{Arc, Mutex, Weak};
use yrs::{
    ClientID, Doc as _Doc, In, NodeID, NodeRef, Options, Out, Reporter, StateVector, Subdocs, Update, Uuid
};
use yrs::lib0::{Decode, Encode, Encoder, EncoderV1};
use crate::text::Text;
use crate::array::Array;
use crate::map::Map;
use crate::node::{Node, NodeEvent};
use crate::transaction::{DocumentLocation, DocumentSlot, ReadTransaction, SubdocLink, Transaction, WriteTransaction};
use crate::subscription::{Callback, Subscription};
use crate::undo::UndoTracker;
use crate::xml::XmlFragment;


#[pyclass(from_py_object)]
#[derive(Clone)]
pub struct Doc {
    pub(crate) doc: Arc<DocumentSlot>,
    guid: Uuid,
    client_id: ClientID,
    observers: Arc<Mutex<DocObservers>>,
}

impl Doc {
    pub fn from(doc: _Doc) -> Self {
        let guid = doc.guid().clone();
        let client_id = doc.client_id();
        Self::with_location(DocumentLocation::Root(Some(Box::new(doc))), guid, client_id)
    }

    pub(crate) fn guid_ref(&self) -> &Uuid {
        &self.guid
    }

    pub(crate) fn begin_transaction(&self, origin: Option<i128>) -> PyResult<Transaction> {
        Transaction::from_doc(self.doc.clone(), self.observers.clone(), origin)
    }

    pub(crate) fn document_path(&self) -> (Arc<DocumentSlot>, Vec<SubdocLink>) {
        let mut root = self.doc.clone();
        let mut path = Vec::new();
        loop {
            let parent = match &*root.lock().unwrap() {
                DocumentLocation::Root(_) => break,
                DocumentLocation::Attached { parent, link } => {
                    path.push(link.clone());
                    parent.clone()
                }
            };
            root = parent;
        }
        path.reverse();
        (root, path)
    }

    pub(crate) fn track_undo(&self, tracker: &Arc<UndoTracker>) -> PyResult<()> {
        let mut observers = self.observers.lock().unwrap();
        if observers.transaction_active {
            return Err(PyRuntimeError::new_err("Cannot acquire transaction"));
        }
        observers.undo.retain(|tracker| tracker.strong_count() > 0);
        observers.undo.push(Arc::downgrade(tracker));
        Ok(())
    }

    fn with_location(location: DocumentLocation, guid: Uuid, client_id: ClientID) -> Self {
        let doc = Arc::new(Mutex::new(location));
        let observers = DocObservers {
            document: Arc::downgrade(&doc),
            ..DocObservers::default()
        };
        Doc {
            doc,
            guid,
            client_id,
            observers: Arc::new(Mutex::new(observers)),
        }
    }

    pub(crate) fn from_subdoc(parent: Arc<DocumentSlot>, child: &_Doc) -> PyResult<Self> {
        let guid = child.guid().clone();
        let id = child.node_id()
            .ok_or_else(|| PyRuntimeError::new_err("Subdocument is no longer attached"))?;
        let link = SubdocLink { guid: guid.clone(), id };
        Ok(Self::with_location(DocumentLocation::Attached { parent, link }, guid, child.client_id()))
    }

    fn attachment(&self) -> Option<(Arc<DocumentSlot>, SubdocLink)> {
        match &*self.doc.lock().unwrap() {
            DocumentLocation::Root(_) => None,
            DocumentLocation::Attached { parent, link } => Some((parent.clone(), link.clone())),
        }
    }

    pub(crate) fn attach(
        &self,
        parent: Arc<DocumentSlot>,
        node: &mut NodeRef<&mut WriteTransaction<'static>>,
        insert: impl FnOnce(&mut NodeRef<&mut WriteTransaction<'static>>, In<'static>),
    ) -> PyResult<()> {
        if node.txn().subdoc(&self.guid).is_some() {
            return Err(PyValueError::new_err("A subdocument with this GUID already exists"));
        }
        let mut location = self.doc.lock().unwrap();
        let child = match &mut *location {
            DocumentLocation::Root(slot) => slot.take().ok_or_else(|| {
                PyRuntimeError::new_err("Cannot insert a document that has an active transaction")
            })?,
            DocumentLocation::Attached { .. } => {
                return Err(PyValueError::new_err("The subdocument is already attached"));
            }
        };
        insert(node, In::Doc(child));
        let id = node.txn().subdoc(&self.guid)
            .and_then(_Doc::node_id)
            .expect("A newly inserted subdocument has an item ID");
        let link = SubdocLink { guid: self.guid.clone(), id };
        *location = DocumentLocation::Attached { parent, link };
        Ok(())
    }
    /// Internal: create a new Doc from a Snapshot and an original Doc
    pub fn _from_snapshot_impl(
        _original: &Self,
        snapshot: &crate::snapshot::Snapshot,
        txn: &Transaction,
    ) -> PyResult<Self> {
        // Read the original doc through the given transaction, which may be the ongoing one:
        // acquiring a new transaction would block forever in that case
        let mut t0 = txn.transaction()?;
        let t1 = t0.as_mut().unwrap();
        let txn_orig = t1.as_ref();
        // Create a new Doc with the same options as the original, but a new client ID
        let mut options = yrs::Options::default();
        let original = txn_orig.doc();
        options.skip_gc = original.skip_gc();
        options.collection_id = original.collection_id().cloned();
        options.guid = original.guid().clone();
        let mut new_doc = yrs::Doc::with_options(options);
        // Encode the update from the snapshot
        let mut encoder = EncoderV1::new();
        txn_orig
            .encode_state_from_snapshot(&snapshot.snapshot, &mut encoder)
            .map_err(|err| match *err {
                yrs::Error::Gc => PyValueError::new_err(
                    "Restoring a snapshot requires a document with skip_gc=True",
                ),
                err => PyRuntimeError::new_err(format!("Cannot restore snapshot: {}", err)),
            })?;
        let update = yrs::Update::decode_v1(&encoder.to_vec()).unwrap();
        {
            let mut txn = new_doc.transact_mut();
            txn.apply_update(update).unwrap();
        }
        {
            let mut txn = new_doc.transact_mut();
            for (name, _) in txn_orig.root_refs() {
                txn.node_mut(name);
            }
        }
        Ok(Doc::from(new_doc))
    }
}

#[pymethods]
impl Doc {
    #[new]
    fn new(
        client_id: &Bound<'_, PyAny>,
        skip_gc: &Bound<'_, PyAny>,
        guid: &Bound<'_, PyAny>,
    ) -> PyResult<Self> {
        let mut options = Options::default();
        if !client_id.is_none() {
            let _client_id: u64 = client_id.cast::<PyInt>()
                .map_err(|_| PyValueError::new_err("client_id must be an integer"))?
                .extract()
                .map_err(|_| PyValueError::new_err("client_id must be a valid u64"))?;
            if _client_id > 9007199254740991 {  // 2 ** 53 - 1
                return Err(PyValueError::new_err("client_id cannot overflow 53 bits"));
            }
            options.client_id = ClientID::new(_client_id);
        }
        if !skip_gc.is_none() {
            let _skip_gc: bool = skip_gc.cast::<PyBool>()
                .map_err(|_| PyValueError::new_err("skip_gc must be a boolean"))?
                .extract()
                .map_err(|_| PyValueError::new_err("skip_gc must be a valid bool"))?;
            options.skip_gc = _skip_gc;
        }
        if !guid.is_none() {
            let guid: String = guid
                .cast::<PyString>()
                .map_err(|_| PyValueError::new_err("guid must be a string"))?
                .extract()
                .map_err(|_| PyValueError::new_err("guid must be a valid string"))?;
            options.guid = Arc::<str>::from(guid);
        }
        let doc = _Doc::with_options(options);
        Ok(Doc::from(doc))
    }

    #[staticmethod]
    #[pyo3(name = "from_snapshot")]
    pub fn from_snapshot(py: Python<'_>, snapshot: PyRef<'_, crate::snapshot::Snapshot>, doc: PyRef<'_, Doc>, txn: &Transaction) -> PyResult<Py<Doc>> {
        let restored = Doc::_from_snapshot_impl(&doc, &snapshot, txn)?;
        Py::new(py, restored)
    }

    fn guid(&mut self) -> String {
        self.guid.to_string()
    }

    fn client_id(&mut self) -> u64 {
        self.client_id.get()
    }

    fn is_same(&self, other: &Doc) -> bool {
        if Arc::ptr_eq(&self.doc, &other.doc) {
            return true;
        }
        match (self.attachment(), other.attachment()) {
            (Some((parent, link)), Some((other_parent, other_link))) => {
                Arc::ptr_eq(&parent, &other_parent) && link == other_link
            }
            _ => false,
        }
    }

    fn contains_subdocs(&self, docs: Vec<PyRef<'_, Doc>>) -> Option<Vec<bool>> {
        let txn = Transaction::from_doc(self.doc.clone(), self.observers.clone(), None).ok()?;
        let guard = txn.transaction().ok()?;
        let txn = guard.as_ref().unwrap().as_ref();
        let snapshot = txn.snapshot();
        Some(docs.iter().map(|doc| {
            let Some((parent, link)) = doc.attachment() else {
                return false;
            };
            Arc::ptr_eq(&parent, &self.doc)
                && !link.is_deleted(&snapshot.delete_set)
                && txn.subdoc(&link.guid).and_then(_Doc::node_id).as_ref() == Some(&link.id)
        }).collect())
    }

    fn get_or_insert_node(&self, txn: &Transaction, name: &str) -> PyResult<Node> {
        let mut guard = txn.transaction()?;
        let txn = guard.as_mut().unwrap().as_mut();
        let id = NodeID::from(name);
        txn.node_mut(id.clone());
        Ok(Node::with_observers(id, Arc::downgrade(&self.observers)))
    }

    fn track_subdocs(&self) -> Option<SubdocChanges> {
        let changes = Arc::new(Mutex::new(HashSet::new()));
        let mut observers = self.observers.lock().unwrap();
        if observers.transaction_active {
            return None;
        }
        observers.trackers.retain(|tracker| tracker.strong_count() > 0);
        observers.trackers.push(Arc::downgrade(&changes));
        Some(SubdocChanges { changes })
    }

    fn get_or_insert_text(
        &mut self,
        py: Python<'_>,
        txn: &mut Transaction,
        name: &str,
    ) -> PyResult<Py<Text>> {
        Py::new(py, Text::from_node(self.get_or_insert_node(txn, name)?))
    }

    fn get_or_insert_array(
        &mut self,
        py: Python<'_>,
        txn: &mut Transaction,
        name: &str,
    ) -> PyResult<Py<Array>> {
        Py::new(py, Array::from_node(self.get_or_insert_node(txn, name)?))
    }

    fn get_or_insert_map(
        &mut self,
        py: Python<'_>,
        txn: &mut Transaction,
        name: &str,
    ) -> PyResult<Py<Map>> {
        Py::new(py, Map::from_node(self.get_or_insert_node(txn, name)?))
    }

    fn get_or_insert_xml_fragment(
        &mut self,
        txn: &mut Transaction,
        name: &str,
    ) -> PyResult<XmlFragment> {
        Ok(XmlFragment::from_node(self.get_or_insert_node(txn, name)?))
    }

    fn create_transaction(&self, py: Python<'_>) -> PyResult<Py<Transaction>> {
        Py::new(py, self.begin_transaction(None)?)
    }

    fn create_transaction_with_origin(&self, py: Python<'_>, origin: i128) -> PyResult<Py<Transaction>> {
        Py::new(py, self.begin_transaction(Some(origin))?)
    }

    fn get_state(&self, txn: &Transaction) -> PyResult<Py<PyAny>> {
        let mut _t = txn.transaction()?;
        let t1 = _t.as_mut().unwrap();
        let t = t1.as_ref();
        let state = t.state_vector().encode_v1();
        Ok(Python::attach(|py| PyBytes::new(py, &state).into()))
    }

    fn get_update(&self, txn: &Transaction, state: &Bound<'_, PyBytes>) -> PyResult<Py<PyAny>> {
        let mut _t = txn.transaction()?;
        let t1 = _t.as_mut().unwrap();
        let t = t1.as_ref();
        let state: &[u8] = state.extract()?;
        let Ok(state_vector) = StateVector::decode_v1(&state) else {
            return Err(PyValueError::new_err("Cannot decode state"));
        };
        let update = t.encode_diff_v1(&state_vector);
        let bytes: Py<PyAny> = Python::attach(|py| PyBytes::new(py, &update).into());
        Ok(bytes)
    }

    fn apply_update(&mut self, txn: &mut Transaction, update: &Bound<'_, PyBytes>) -> PyResult<()> {
        let u = Update::decode_v1(update.as_bytes())
            .map_err(|e| PyValueError::new_err(format!("Cannot decode update: {}", e)))?;
        let mut _t = txn.transaction()?;
        let t = _t.as_mut().unwrap().as_mut();
        t.apply_update(u)
            .map_err(|e| PyRuntimeError::new_err(format!("Cannot apply update: {}", e)))
    }

    fn roots(&self, py: Python<'_>, txn: &mut Transaction) -> PyResult<Py<PyAny>> {
        let mut t0 = txn.transaction()?;
        let t1 = t0.as_mut().unwrap();
        let t = t1.as_ref();
        let result = PyDict::new(py);
        for (k, v) in t.root_refs() {
            if let Out::Node(node) = v {
                result.set_item(k, Py::new(py, Node::with_observers(node.id, Arc::downgrade(&self.observers)))?)?;
            }
        }
        Ok(result.into())
    }

    pub fn observe(&mut self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.subscribe(py, f, |observers| &mut observers.transactions)
    }

    fn observe_node(
        &self,
        py: Python<'_>,
        node: &Node,
        f: Py<PyAny>,
    ) -> PyResult<Py<Subscription>> {
        subscribe_node(py, &self.observers, node.id.clone(), false, f)
    }

    fn observe_node_deep(
        &self,
        py: Python<'_>,
        node: &Node,
        f: Py<PyAny>,
    ) -> PyResult<Py<Subscription>> {
        subscribe_node(py, &self.observers, node.id.clone(), true, f)
    }

    pub fn observe_subdocs(&mut self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.subscribe(py, f, |observers| &mut observers.subdocs)
    }
}

impl Doc {
    fn subscribe(
        &self,
        py: Python<'_>,
        f: Py<PyAny>,
        callbacks: fn(&mut DocObservers) -> &mut BTreeMap<u64, Arc<Callback>>,
    ) -> PyResult<Py<Subscription>> {
        let observers = Arc::downgrade(&self.observers);
        let (subscription, callback) = Subscription::new(f, move |key| {
            if let Some(observers) = observers.upgrade() {
                let callback = callbacks(&mut observers.lock().unwrap()).remove(&key);
                drop(callback);
            }
        });
        {
            let mut observers = self.observers.lock().unwrap();
            if observers.transaction_active {
                return Err(PyRuntimeError::new_err(
                    "Cannot observe the document while a transaction is in progress",
                ));
            }
            callbacks(&mut observers).insert(callback.key, Arc::new(callback));
        }
        Py::new(py, subscription)
    }
}

type TrackedSubdocs = Mutex<HashSet<Uuid>>;

#[derive(Clone)]
struct NodeObserver {
    id: NodeID,
    deep: bool,
    callback: Arc<Callback>,
}

pub(crate) fn subscribe_node(
    py: Python<'_>,
    registry: &Arc<Mutex<DocObservers>>,
    id: NodeID,
    deep: bool,
    f: Py<PyAny>,
) -> PyResult<Py<Subscription>> {
    let observers = Arc::downgrade(registry);
    let (subscription, callback) = Subscription::new(f, move |key| {
        if let Some(observers) = observers.upgrade() {
            let entry = observers.lock().unwrap().nodes.remove(&key);
            drop(entry);
        }
    });
    registry.lock().unwrap().nodes.insert(
        callback.key,
        NodeObserver { id, deep, callback: Arc::new(callback) },
    );
    Py::new(py, subscription)
}

#[derive(Default)]
pub(crate) struct DocObservers {
    pub(crate) document: Weak<DocumentSlot>,
    pub(crate) transaction_active: bool,
    transactions: BTreeMap<u64, Arc<Callback>>,
    subdocs: BTreeMap<u64, Arc<Callback>>,
    trackers: Vec<Weak<TrackedSubdocs>>,
    nodes: BTreeMap<u64, NodeObserver>,
    undo: Vec<Weak<UndoTracker>>,
}

pub(crate) struct DocReporter {
    observers: Arc<Mutex<DocObservers>>,
    subdocs: Subdocs,
    pub(crate) error: Option<PyErr>,
}

impl DocReporter {
    pub(crate) fn new(observers: Arc<Mutex<DocObservers>>) -> Self {
        Self { observers, subdocs: Subdocs::default(), error: None }
    }
}

impl Reporter for DocReporter {
    type Encoder = EncoderV1;

    fn subdocs(&mut self) -> Option<&mut Subdocs> {
        Some(&mut self.subdocs)
    }

    fn committing(&mut self, txn: &ReadTransaction<'_>) {
        let trackers = {
            let mut observers = self.observers.lock().unwrap();
            let trackers = observers.undo.iter().filter_map(Weak::upgrade).collect::<Vec<_>>();
            observers.undo.retain(|tracker| tracker.strong_count() > 0);
            trackers
        };
        for tracker in trackers {
            tracker.track(txn);
        }
        let callbacks = self.observers.lock().unwrap().nodes.values()
            .filter(|observer| {
                txn.is_modified(observer.id.clone(), false)
                    || (observer.deep && txn.is_modified(observer.id.clone(), true))
            })
            .cloned()
            .collect::<Vec<_>>();
        if callbacks.is_empty() {
            return;
        }
        Python::attach(|py| {
            for NodeObserver { id, deep, callback } in callbacks {
                let Some(f) = callback.get(py) else {
                    continue;
                };
                let scope = CallbackScope::new();
                let result = if deep {
                    let mut modified = txn.modified_within(id.clone())
                        .map(|node| (node.path(), node.id()))
                        .collect::<Vec<_>>();
                    modified.sort_by_key(|(path, _)| path.len());
                    let prefix = txn.node(id).map_or(0, |node| node.path().len());
                    let events = modified.into_iter()
                        .map(|(path, id)| {
                            let path = path.into_iter().skip(prefix).collect();
                            NodeEvent::new(py, txn, Node::with_observers(id, Arc::downgrade(&self.observers)), path, scope.lifetime())
                        })
                        .collect::<PyResult<Vec<_>>>();
                    events.and_then(|events| {
                        if events.is_empty() {
                            return Ok(());
                        }
                        f.call1(py, (PyList::new(py, events)?,)).map(|_| ())
                    })
                } else {
                    NodeEvent::new(py, txn, Node::with_observers(id, Arc::downgrade(&self.observers)), Default::default(), scope.lifetime())
                        .and_then(|event| f.call1(py, (event,)).map(|_| ()))
                };
                if let Err(err) = result {
                    self.error.get_or_insert(err);
                }
            }
        });
    }

    fn committed(&mut self, txn: &ReadTransaction<'_>) {
        let subdocs_changed = !self.subdocs.added().is_empty()
            || !self.subdocs.removed().is_empty()
            || !self.subdocs.loaded().is_empty();
        let (transactions, subdocs) = {
            let mut observers = self.observers.lock().unwrap();
            if subdocs_changed {
                observers.trackers.retain(|tracker| {
                    let Some(tracker) = tracker.upgrade() else {
                        return false;
                    };
                    let mut changes = tracker.lock().unwrap();
                    changes.extend(self.subdocs.added().iter().cloned());
                    changes.extend(self.subdocs.removed().iter().cloned());
                    true
                });
            }
            let transactions = if txn.has_changes() {
                observers.transactions.values().cloned().collect::<Vec<_>>()
            } else {
                Vec::new()
            };
            let subdocs = if subdocs_changed {
                observers.subdocs.values().cloned().collect::<Vec<_>>()
            } else {
                Vec::new()
            };
            (transactions, subdocs)
        };
        if transactions.is_empty() && subdocs.is_empty() {
            return;
        }
        Python::attach(|py| {
            for callback in transactions {
                if let Some(f) = callback.get(py) {
                    let scope = CallbackScope::new();
                    let event = TransactionEvent::new(py, txn, scope.lifetime());
                    if let Err(err) = f.call1(py, (event,)) {
                        self.error.get_or_insert(err);
                    }
                }
            }
            for callback in subdocs {
                if let Some(f) = callback.get(py) {
                    let event = SubdocsEvent::new(py, &self.subdocs);
                    if let Err(err) = f.call1(py, (event,)) {
                        self.error.get_or_insert(err);
                    }
                }
            }
        });
    }
}

/// GUIDs whose membership may have changed since the previous call to take.
#[pyclass]
pub struct SubdocChanges {
    changes: Arc<TrackedSubdocs>,
}

#[pymethods]
impl SubdocChanges {
    fn take(&self) -> Vec<String> {
        std::mem::take(&mut *self.changes.lock().unwrap())
            .into_iter()
            .map(|guid| guid.to_string())
            .collect()
    }
}

#[pyclass]
pub struct TransactionEvent {
    txn: CallbackPtr<ReadTransaction<'static>>,
    thread: ThreadAffinity,
    before_state: Option<Py<PyBytes>>,
    after_state: Option<Py<PyBytes>>,
    delete_set: Option<Py<PyBytes>>,
    update: Option<Py<PyBytes>>,
    transaction: Option<Py<PyAny>>,
}

impl TransactionEvent {
    fn new(
        py: Python<'_>,
        txn: &ReadTransaction<'_>,
        lifetime: CallbackLifetime,
    ) -> Self {
        let txn = unsafe { std::mem::transmute::<&ReadTransaction<'_>, &ReadTransaction<'static>>(txn) };
        let mut transaction_event = TransactionEvent {
            txn: unsafe { CallbackPtr::new(txn, lifetime) },
            thread: ThreadAffinity::new(),
            before_state: None,
            after_state: None,
            delete_set: None,
            update: None,
            transaction: None,
        };
        transaction_event
            .update(py)
            .expect("New observer scope is valid");
        transaction_event
    }
}

#[pymethods]
impl TransactionEvent {
    #[getter]
    pub fn transaction<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        self.thread.check();
        let _lease = self.txn.borrow()?;
        if let Some(transaction) = &self.transaction {
            Ok(transaction.clone_ref(py).into_bound(py))
        } else {
            let transaction = Transaction::borrowed(self.txn.clone()).into_bound_py_any(py)?;
            self.transaction = Some(transaction.clone().unbind());
            Ok(transaction)
        }
    }

    #[getter]
    pub fn before_state<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        self.thread.check();
        Ok(if let Some(before_state) = &self.before_state {
            before_state.clone_ref(py).into_bound(py)
        } else {
            let before_state = self.txn.borrow()?.before_state().encode_v1();
            let before_state = PyBytes::new(py, &before_state);
            self.before_state = Some(before_state.clone().unbind());
            before_state
        })
    }

    #[getter]
    pub fn after_state<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        self.thread.check();
        Ok(if let Some(after_state) = &self.after_state {
            after_state.clone_ref(py).into_bound(py)
        } else {
            let after_state = self.txn.borrow()?.after_state().encode_v1();
            let after_state = PyBytes::new(py, &after_state);
            self.after_state = Some(after_state.clone().unbind());
            after_state
        })
    }

    #[getter]
    pub fn delete_set<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        self.thread.check();
        Ok(if let Some(delete_set) = &self.delete_set {
            delete_set.clone_ref(py).into_bound(py)
        } else {
            let delete_set = self.txn.borrow()?.delete_set().encode_v1();
            let delete_set = PyBytes::new(py, &delete_set);
            self.delete_set = Some(delete_set.clone().unbind());
            delete_set
        })
    }

    #[getter]
    pub fn update<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        self.thread.check();
        Ok(if let Some(update) = &self.update {
            update.clone_ref(py).into_bound(py)
        } else {
            let update = &*self.txn.borrow()?.encode_update_v1();
            let update = PyBytes::new(py, &update);
            self.update = Some(update.clone().unbind());
            update
        })
    }
}

#[pyclass]
pub struct SubdocsEvent {
    added: Py<PyAny>,
    removed: Py<PyAny>,
    loaded: Py<PyAny>,
}

impl SubdocsEvent {
    fn new<'py>(py: Python<'py>, event: &Subdocs) -> Self {
        let added: Vec<String> = event.added().iter().map(ToString::to_string).collect();
        let added = PyList::new(py, added).unwrap().into_py_any(py).unwrap();
        let removed: Vec<String> = event.removed().iter().map(ToString::to_string).collect();
        let removed = PyList::new(py, removed).unwrap().into_py_any(py).unwrap();
        let loaded: Vec<String> = event.loaded().iter().map(ToString::to_string).collect();
        let loaded = PyList::new(py, loaded).unwrap().into_py_any(py).unwrap();
        SubdocsEvent {
            added,
            removed,
            loaded,
        }
    }
}

#[pymethods]
impl SubdocsEvent {
    #[getter]
    pub fn added(&mut self, py: Python<'_>) -> Py<PyAny> {
        self.added.clone_ref(py)
    }

    #[getter]
    pub fn removed(&mut self, py: Python<'_>) -> Py<PyAny> {
        self.removed.clone_ref(py)
    }

    #[getter]
    pub fn loaded(&mut self, py: Python<'_>) -> Py<PyAny> {
        self.loaded.clone_ref(py)
    }
}
