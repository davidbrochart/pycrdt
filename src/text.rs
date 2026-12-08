use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator, PyList, PyString, PyTuple};
use yrs::{
    Assoc, Delta, DeltaOptions, Op,
};
use crate::transaction::Transaction;
use crate::subscription::Subscription;
use crate::type_conversions::{py_to_any, py_to_attrs, ToPython};
use crate::array::Array;
use crate::node::Node;
use crate::map::Map;
use crate::sticky_index::StickyIndex;


#[pyclass]
pub struct Text {
    pub text: Node,
}

impl Text {
    pub(crate) fn from_node(text: Node) -> Self {
        Self { text }
    }
}

#[pymethods]
impl Text {
    fn len(&self, txn: &mut Transaction) -> PyResult<u32> {
        self.text.read(txn, |node| Ok(node.len()))
    }

    #[pyo3(signature = (txn, index, chunk, attrs=None))]
    pub(crate) fn insert(
        &self,
        txn: &mut Transaction,
        index: u32,
        chunk: &str,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<()> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        self.text.write(txn, |mut node| {
            if let Some(attrs) = attrs {
                node.insert_text_fmt(index, chunk, &attrs);
            } else {
                node.insert_text(index, chunk);
            }
            Ok(())
        })
    }

    #[pyo3(signature = (txn, index, embed, attrs=None))]
    pub(crate) fn insert_embed(
        &self,
        txn: &mut Transaction,
        index: u32,
        embed: Bound<'_, PyAny>,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<()> {
        let embed = py_to_any(&embed)?;
        let attrs = attrs.map(py_to_attrs).transpose()?;
        self.text.write(txn, |mut node| {
            if let Some(attrs) = attrs {
                node.apply_delta(Delta::new().retain(index).insert_fmt(embed, &attrs));
            } else {
                node.insert(index, embed);
            }
            Ok(())
        })
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_array_prelim<'py>(
        &self,
        txn: &mut Transaction,
        index: u32,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Array> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        let node = self.text.insert_nested(txn, index, None, attrs.as_ref())?;
        Ok(Array::from_node(node))
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_map_prelim<'py>(
        &self,
        txn: &mut Transaction,
        index: u32,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Map> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        let node = self.text.insert_nested(txn, index, None, attrs.as_ref())?;
        Ok(Map::from_node(node))
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_text_prelim<'py>(
        &self,
        txn: &mut Transaction,
        index: u32,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Text> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        let node = self.text.insert_nested(txn, index, None, attrs.as_ref())?;
        Ok(Self::from_node(node))
    }

    pub(crate) fn format(
        &self,
        txn: &mut Transaction,
        index: u32,
        len: u32,
        attrs: Bound<'_, PyIterator>,
    ) -> PyResult<()> {
        let attrs = py_to_attrs(attrs)?;
        self.text.write(txn, |mut node| {
            let len = len.min(node.len().saturating_sub(index));
            if len > 0 {
                node.format(index, len, &attrs);
            }
            Ok(())
        })
    }

    fn remove_range(&self, txn: &mut Transaction, index: u32, len: u32) -> PyResult<()> {
        self.text.remove_children(txn, index, len)
    }

    fn get_string<'py>(
        &mut self,
        py: Python<'py>,
        txn: &mut Transaction,
    ) -> PyResult<Bound<'py, PyString>> {
        Ok(PyString::new(py, &self.text.get_string(txn)?))
    }

    pub(crate) fn diff<'py>(&self, py: Python<'py>, txn: &mut Transaction) -> PyResult<Bound<'py, PyList>> {
        self.text.read(txn, |node| {
            let result = PyList::empty(py);
            for op in node.delta(&DeltaOptions::default()).children {
                let (values, format) = match op {
                    Op::InsertText { text, format, .. } => {
                        (vec![PyString::new(py, &text).into_any()], format)
                    }
                    Op::Insert { items, format, .. } => {
                        (items.into_iter().map(|value| self.text.value(py, node.txn(), value)).collect::<PyResult<_>>()?, format)
                    }
                    _ => continue,
                };
                let attrs = if let Some(attrs) = format {
                    let result = PyDict::new(py);
                    for (name, value) in *attrs {
                        result.set_item(PyString::intern(py, &name), value.into_py(py))?;
                    }
                    result.into_any()
                } else {
                    py.None().into_bound(py)
                };
                for value in values {
                    result.append(PyTuple::new(py, [value, attrs.clone()])?)?;
                }
            }
            Ok(result)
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
        self.text.read(txn, |node| Py::new(py, StickyIndex::from(node.sticky_index(index, assoc))))
    }

    fn observe(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.text.subscribe(py, false, f)
    }

    fn observe_deep(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
        self.text.subscribe(py, true, f)
    }
}
