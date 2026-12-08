use pyo3::prelude::*;
use pyo3::exceptions::{PyValueError, PyTypeError};
use pyo3::types::{PyString, PyList};
use yrs::Any;
use crate::transaction::Transaction;
use crate::subscription::Subscription;
use crate::text::Text;
use crate::array::Array;
use crate::node::Node;
use crate::doc::Doc;
use crate::xml::XmlFragment;


#[pyclass]
pub struct Map {
    pub map: Node,
}

impl Map {
    pub(crate) fn from_node(map: Node) -> Self {
        Self { map }
    }
}

#[pymethods]
impl Map {
    fn len(&self, txn: &mut Transaction) -> PyResult<u32> {
        self.map.read(txn, |node| Ok(node.attr_len()))
    }

    fn insert(&self, txn: &mut Transaction, key: &str, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.map.set_attr(txn, key, value)
    }

    fn insert_text_prelim(&self, txn: &mut Transaction, key: &str) -> PyResult<Text> {
        Ok(Text::from_node(self.map.set_node_attr(txn, key, None)?))
    }

    fn insert_array_prelim(&self, txn: &mut Transaction, key: &str) -> PyResult<Array> {
        Ok(Array::from_node(self.map.set_node_attr(txn, key, None)?))
    }

    fn insert_map_prelim(&self, txn: &mut Transaction, key: &str) -> PyResult<Map> {
        Ok(Self::from_node(self.map.set_node_attr(txn, key, None)?))
    }

    fn insert_xmlfragment_prelim(&self, txn: &mut Transaction, key: &str) -> PyResult<XmlFragment> {
        Ok(XmlFragment::from_node(self.map.set_node_attr(txn, key, None)?))
    }

    fn insert_xmlelement_prelim(&self, _txn: &mut Transaction, _key: &str) -> PyResult<Py<PyAny>> {
        Err(PyTypeError::new_err("Cannot insert an XmlElement into a map - insert it into an XmlFragment and insert that into the map"))
    }

    fn insert_xmltext_prelim(&self, _txn: &mut Transaction, _key: &str) -> PyResult<Py<PyAny>> {
        Err(PyTypeError::new_err("Cannot insert an XmlText into a map - insert it into an XmlFragment and insert that into the map"))
    }

    fn insert_doc(&self, txn: &mut Transaction, key: &str, doc: &Bound<'_, PyAny>) -> PyResult<()> {
        let child: Doc = doc.extract().map_err(|_| PyTypeError::new_err("Expected Doc object"))?;
        self.map.set_doc_attr(txn, key, &child)
    }

    fn remove(&self, txn: &mut Transaction, key: &str) -> PyResult<()> {
        self.map.write(txn, |mut node| {
            node.remove_attr(key);
            Ok(())
        })
    }

    fn get<'py>(
        &self,
        py: Python<'py>,
        txn: &mut Transaction,
        key: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        self.map.read(txn, |node| {
            let value = node.attr(key).ok_or_else(|| PyValueError::new_err("Key error"))?;
            self.map.value(py, node.txn(), value)
        })
    }

    fn keys<'py>(&self, py: Python<'py>, txn: &mut Transaction) -> PyResult<Bound<'py, PyList>> {
        self.map.read(txn, |node| {
            PyList::new(py, node.attr_keys().collect::<Vec<_>>())
        })
    }

    fn values<'py>(&self, py: Python<'py>, txn: &mut Transaction) -> PyResult<Bound<'py, PyList>> {
        self.map.read(txn, |node| {
            let result = PyList::empty(py);
            for value in node.attr_values() {
                result.append(self.map.value(py, node.txn(), value)?)?;
            }
            Ok(result)
        })
    }

    fn items<'py>(&self, py: Python<'py>, txn: &mut Transaction) -> PyResult<Bound<'py, PyList>> {
        self.map.read(txn, |node| {
            let result = PyList::empty(py);
            for (key, value) in node.attrs() {
                result.append((key, self.map.value(py, node.txn(), value)?))?;
            }
            Ok(result)
        })
    }

    fn to_json(&mut self, txn: &mut Transaction) -> PyResult<Py<PyAny>> {
        self.map.read(txn, |node| {
            let mut json = String::new();
            if let Any::Map(value) = node.to_json() {
                if let Some(attrs) = value.get("attrs") {
                    attrs.to_json(&mut json);
                }
            }
            if json.is_empty() {
                json.push_str("{}");
            }
            Ok(Python::attach(|py| PyString::new(py, &json).into()))
        })
    }

    /// Returns true if the given key exists in the map.
    fn has(&self, txn: &mut Transaction, key: &str) -> PyResult<bool> {
        self.map.read(txn, |node| Ok(node.contains_attr(key)))
    }

    pub fn observe(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.map.subscribe(py, false, f)
    }

    pub fn observe_deep(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.map.subscribe(py, true, f)
    }
}
