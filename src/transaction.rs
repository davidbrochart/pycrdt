use crate::doc::{DocObservers, DocReporter};
use crate::thread_affinity::{CallbackLifetime, CallbackPtr, ThreadAffinity};
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use std::ptr::NonNull;
use std::sync::{Arc, Mutex, MutexGuard, TryLockError};
use yrs::{Doc, IdSet, NodeID, Origin, Transaction as YrsTransaction, Uuid};

pub type ReadTransaction<'doc> = YrsTransaction<&'doc Doc>;
pub(crate) type WriteTransaction<'doc> = YrsTransaction<&'doc mut Doc>;

pub(crate) type DocumentSlot = Mutex<DocumentLocation>;

pub(crate) enum DocumentLocation {
    Root(Option<Box<Doc>>),
    Attached {
        parent: Arc<DocumentSlot>,
        link: SubdocLink,
    },
}

#[derive(Clone, PartialEq, Eq)]
pub(crate) struct SubdocLink {
    pub(crate) guid: Uuid,
    pub(crate) id: NodeID,
}

impl SubdocLink {
    pub(crate) fn is_deleted(&self, deletes: &IdSet) -> bool {
        match &self.id {
            NodeID::Nested(id) => deletes.contains(id),
            NodeID::Root(_) => false,
        }
    }
}

pub(crate) fn resolve_doc_mut<'a>(
    mut doc: &'a mut Doc,
    path: &[SubdocLink],
) -> PyResult<&'a mut Doc> {
    let unattached = || PyRuntimeError::new_err("Subdocument is no longer attached");
    for link in path {
        // Yrs can retain the GUID after an insertion and deletion cancel out.
        if link.is_deleted(&doc.transact().snapshot().delete_set) {
            return Err(unattached());
        }
        doc = doc.subdocs_mut()
            .find(|child| child.guid() == &link.guid && child.node_id().as_ref() == Some(&link.id))
            .ok_or_else(unattached)?;
    }
    Ok(doc)
}

pub(crate) struct DocumentLease {
    ptr: NonNull<Doc>,
    slot: Arc<DocumentSlot>,
    observers: Arc<Mutex<DocObservers>>,
}

// SAFETY: the lease exclusively owns the document. After it enters a transaction,
// access to both the lease and the transaction's borrow is serialized by its mutex.
unsafe impl Send for DocumentLease {}

impl Drop for DocumentLease {
    fn drop(&mut self) {
        // SAFETY: the lease was created with Box::leak and its transaction has ended.
        let doc = unsafe { Box::from_raw(self.ptr.as_ptr()) };
        let mut observers = self.observers.lock().unwrap();
        *self.slot.lock().unwrap() = DocumentLocation::Root(Some(doc));
        observers.transaction_active = false;
    }
}

pub(crate) enum Cell {
    Owned(WriteTransaction<'static>, DocumentLease),
    Borrowed(CallbackPtr<ReadTransaction<'static>>),
    Committed { origin: Option<Origin>, _document: DocumentLease },
}

impl AsRef<ReadTransaction<'static>> for Cell {
    fn as_ref(&self) -> &ReadTransaction<'static> {
        match self {
            Cell::Owned(v, _) => v.as_readonly(),
            // SAFETY: callers access Cell through TransactionGuard, which holds
            // the callback validity lease until all borrowed references are released.
            Cell::Borrowed(v) => unsafe { v.as_ref() },
            Cell::Committed { .. } => unreachable!("Committed transactions cannot be borrowed"),
        }
    }
}

impl AsMut<WriteTransaction<'static>> for Cell {
    fn as_mut(&mut self) -> &mut WriteTransaction<'static> {
        match self {
            Cell::Owned(v, _) => v,
            Cell::Committed { .. } => unreachable!("Committed transactions cannot be borrowed"),
            Cell::Borrowed(_) => {
                panic!(
                    "Transactions executed in context of observer callbacks cannot be used to modify document structure"
                )
            }
        }
    }
}

#[pyclass]
pub struct Transaction {
    inner: Mutex<Option<Cell>>,
    // Owning transactions can move between threads under inner's mutex.
    // Only non-owning callback transactions retain creator-thread affinity.
    thread: Option<ThreadAffinity>,
    lifetime: Option<CallbackLifetime>,
}

impl Transaction {
    pub(crate) fn from_doc(
        slot: Arc<DocumentSlot>,
        observers: Arc<Mutex<DocObservers>>,
        origin: Option<i128>,
    ) -> PyResult<Self> {
        let mut registry = observers.lock().unwrap();
        let mut path = Vec::new();
        let mut root = slot;
        let doc = loop {
            let parent = {
                let mut location = root.lock().unwrap();
                match &mut *location {
                    DocumentLocation::Root(doc) => break doc.take()
                        .ok_or_else(|| PyRuntimeError::new_err("Already in a transaction"))?,
                    DocumentLocation::Attached { parent, link } => {
                        path.push(link.clone());
                        parent.clone()
                    }
                }
            };
            root = parent;
        };
        registry.transaction_active = true;
        drop(registry);
        let ptr = NonNull::from(Box::leak(doc));
        let lease = DocumentLease { ptr, slot: root, observers };
        // SAFETY: Cell drops the transaction before the lease. The document is
        // inaccessible through the slot until the lease returns it.
        let doc = unsafe { &mut *ptr.as_ptr() };
        path.reverse();
        let doc = resolve_doc_mut(doc, &path)?;
        let txn = match origin {
            Some(origin) => doc.transact_mut_with(origin),
            None => doc.transact_mut(),
        };
        Ok(Self {
            inner: Mutex::new(Some(Cell::Owned(txn, lease))),
            thread: None,
            lifetime: None,
        })
    }

}

pub(crate) struct TransactionGuard<'a> {
    inner: MutexGuard<'a, Option<Cell>>,
    _lease: Option<std::sync::RwLockReadGuard<'a, bool>>,
}

impl std::ops::Deref for TransactionGuard<'_> {
    type Target = Option<Cell>;
    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl std::ops::DerefMut for TransactionGuard<'_> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.inner
    }
}

impl Transaction {
    pub fn borrowed(ptr: CallbackPtr<ReadTransaction<'static>>) -> Self {
        Self {
            lifetime: Some(ptr.lifetime()),
            inner: Mutex::new(Some(Cell::Borrowed(ptr))),
            thread: Some(ThreadAffinity::new()),
        }
    }

    fn guard(&self) -> PyResult<TransactionGuard<'_>> {
        if let Some(thread) = &self.thread {
            thread.check();
        }
        let lease = self
            .lifetime
            .as_ref()
            .map(CallbackLifetime::borrow)
            .transpose()?;
        let inner = match self.inner.try_lock() {
            Ok(transaction) => transaction,
            // PyO3 catches Rust panics. Like the previous RefCell, allow cleanup
            // after a panic rather than leaving the document locked forever.
            Err(TryLockError::Poisoned(err)) => err.into_inner(),
            Err(TryLockError::WouldBlock) => {
                return Err(pyo3::exceptions::PyRuntimeError::new_err(
                    "Transaction already borrowed",
                ));
            }
        };
        if inner.is_none() {
            return Err(pyo3::exceptions::PyRuntimeError::new_err(
                "Transaction is no longer valid",
            ));
        }
        Ok(TransactionGuard {
            inner,
            _lease: lease,
        })
    }

    pub(crate) fn transaction(&self) -> PyResult<TransactionGuard<'_>> {
        let guard = self.guard()?;
        if matches!(guard.as_ref(), Some(Cell::Committed { .. })) {
            return Err(pyo3::exceptions::PyRuntimeError::new_err(
                "Transaction has already been committed",
            ));
        }
        Ok(guard)
    }
}

#[pymethods]
impl Transaction {
    pub fn commit(&mut self, py: Python<'_>) -> PyResult<()> {
        let mut guard = self.guard()?;
        match guard.as_mut().unwrap() {
            Cell::Owned(txn, _) => {
                let origin = txn.origin().cloned();
                let Some(Cell::Owned(txn, document)) = guard.take() else {
                    unreachable!();
                };
                let mut reporter = DocReporter::new(document.observers.clone());
                guard.replace(Cell::Committed { origin, _document: document });
                txn.commit(&mut reporter);
                if let Some(err) = reporter.error {
                    return Err(err);
                }
            }
            Cell::Committed { .. } => return Ok(()),
            Cell::Borrowed(_) => {
                return Err(pyo3::exceptions::PyRuntimeError::new_err(
                    "Cannot commit an observer callback transaction",
                ));
            }
        }
        // Check if any Python exception was raised during commit (e.g., in callbacks)
        if let Some(err) = pyo3::PyErr::take(py) {
            return Err(err);
        }
        Ok(())
    }

    pub fn drop(&self) -> PyResult<()> {
        if let Some(thread) = &self.thread {
            thread.check();
        }
        let transaction = {
            let mut inner = match self.inner.try_lock() {
                Ok(inner) => inner,
                Err(TryLockError::Poisoned(err)) => err.into_inner(),
                Err(TryLockError::WouldBlock) => {
                    return Err(pyo3::exceptions::PyRuntimeError::new_err(
                        "Transaction already borrowed",
                    ));
                }
            };
            inner.take()
        };
        drop(transaction);
        Ok(())
    }

    pub fn origin(&self) -> PyResult<Option<i128>> {
        let transaction = self.guard()?;
        let origin = match transaction.as_ref().unwrap() {
            Cell::Committed { origin, .. } => origin.as_ref(),
            active => active.as_ref().origin(),
        };
        let Some(origin) = origin else {
            return Ok(None);
        };
        let data = origin.as_ref();
        Ok(if data.len() == std::mem::size_of::<usize>() {
            let mut bytes = [0; 16];
            bytes[16 - data.len()..].copy_from_slice(data);
            Some(i128::from_be_bytes(bytes))
        } else {
            let Ok(data): Result<[u8; 16], _> = data.try_into() else {
                return Ok(None);
            };
            Some(i128::from_be_bytes(data))
        })
    }
}
