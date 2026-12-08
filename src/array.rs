use pyo3::prelude::*;
use pyo3::exceptions::PyTypeError;
use pyo3::types::PyString;
use yrs::{
    Any, Assoc,
};
use crate::transaction::Transaction;
use crate::subscription::Subscription;
use crate::text::Text;
use crate::node::Node;
use crate::map::Map;
use crate::doc::Doc;
use crate::xml::XmlFragment;
use crate::sticky_index::StickyIndex;


#[pyclass]
pub struct Array {
    pub array: Node,
}

impl Array {
    pub(crate) fn from_node(array: Node) -> Self {
        Self { array }
    }
}

#[pymethods]
impl Array {
    fn len(&self, txn: &mut Transaction) -> PyResult<u32> {
        self.array.read(txn, |node| Ok(node.len()))
    }

    fn insert(&self, txn: &mut Transaction, index: u32, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.array.insert(txn, index, value)
    }

    fn insert_text_prelim(&self, txn: &mut Transaction, index: u32) -> PyResult<Text> {
        Ok(Text::from_node(self.array.insert_nested(txn, index, None, None)?))
    }

    fn insert_array_prelim(&self, txn: &mut Transaction, index: u32) -> PyResult<Array> {
        Ok(Self::from_node(self.array.insert_nested(txn, index, None, None)?))
    }

    fn insert_map_prelim(&self, txn: &mut Transaction, index: u32) -> PyResult<Map> {
        Ok(Map::from_node(self.array.insert_nested(txn, index, None, None)?))
    }

    fn insert_xmlfragment_prelim(
        &self,
        txn: &mut Transaction,
        index: u32,
    ) -> PyResult<XmlFragment> {
        Ok(XmlFragment::from_node(self.array.insert_nested(txn, index, None, None)?))
    }

    fn insert_xmlelement_prelim(&self, _txn: &mut Transaction, _index: u32) -> PyResult<Py<PyAny>> {
        Err(PyTypeError::new_err("Cannot insert an XmlElement into an array - insert it into an XmlFragment and insert that into the array"))
    }

    fn insert_xmltext_prelim(&self, _txn: &mut Transaction, _index: u32) -> PyResult<Py<PyAny>> {
        Err(PyTypeError::new_err("Cannot insert an XmlText into an array - insert it into an XmlFragment and insert that into the array"))
    }

    fn insert_doc(
        &self,
        txn: &mut Transaction,
        index: u32,
        doc: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let child: Doc = doc.extract().map_err(|_| PyTypeError::new_err("Expected Doc object"))?;
        self.array.insert_doc(txn, index, &child)
    }

    fn remove_range(&self, txn: &mut Transaction, index: u32, len: u32) -> PyResult<()> {
        self.array.remove_children(txn, index, len)
    }

    fn get<'py>(
        &self,
        py: Python<'py>,
        txn: &mut Transaction,
        index: u32,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.array.get_child(py, txn, index)
    }

    fn to_json<'py>(
        &mut self,
        py: Python<'py>,
        txn: &mut Transaction,
    ) -> PyResult<Bound<'py, PyString>> {
        self.array.read(txn, |node| {
            let mut json = String::new();
            if let Any::Map(value) = node.to_json() {
                if let Some(children) = value.get("children") {
                    children.to_json(&mut json);
                    return Ok(PyString::new(py, &json));
                }
            }
            Ok(PyString::new(py, "[]"))
        })
    }

    fn sticky_index<'py>(
        &self,
        py: Python<'py>,
        txn: &mut Transaction,
        index: u32,
        assoc: i8,
    ) -> PyResult<Py<StickyIndex>> {
        let assoc = if assoc == 0 { Assoc::After } else { Assoc::Before };
        self.array.read(txn, |node| Py::new(py, StickyIndex::from(node.sticky_index(index, assoc))))
    }

    pub fn observe(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.array.subscribe(py, false, f)
    }

    pub fn observe_deep(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.array.subscribe(py, true, f)
    }
}
