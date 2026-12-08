use crate::array::Array;
use crate::map::Map;
use crate::node::Node;
use crate::subscription::Subscription;
use crate::text::Text;
use crate::transaction::{ReadTransaction, Transaction};
use crate::type_conversions::py_to_attrs;
use pyo3::exceptions::{PyIndexError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyIterator, PyList};
use yrs::node::TypeRef;
use yrs::{NodeID, Out};

fn xml_node<'py>(
    py: Python<'py>,
    txn: &ReadTransaction<'_>,
    id: NodeID,
    owner: &Node,
) -> PyResult<Bound<'py, PyAny>> {
    let node = txn.node(id.clone())
        .ok_or_else(|| PyTypeError::new_err("Expected a shared XML node"))?;
    let binding = owner.related(id.clone());
    if node.name().is_some() {
        Ok(Bound::new(py, XmlElement::from_node(binding))?.into_any())
    } else if matches!(id, NodeID::Root(_)) || matches!(node.as_ref().type_ref(), TypeRef::XmlFragment) {
        Ok(Bound::new(py, XmlFragment::from_node(binding))?.into_any())
    } else {
        Ok(Bound::new(py, XmlText::from_node(binding))?.into_any())
    }
}

fn xml_child<'py>(
    py: Python<'py>,
    txn: &ReadTransaction<'_>,
    out: Out,
    owner: &Node,
) -> PyResult<Bound<'py, PyAny>> {
    let id = out.node_id().ok_or_else(|| PyTypeError::new_err("Expected an XML child node"))?;
    xml_node(py, txn, id, owner)
}

macro_rules! impl_xml {
    ($name:ident, $field:ident, $($methods:tt)*) => {
        #[pyclass(eq, frozen, hash)]
        pub struct $name {
            pub(crate) $field: Node,
        }

        impl $name {
            pub(crate) fn from_node(node: Node) -> Self {
                Self { $field: node }
            }
        }

        impl PartialEq for $name {
            fn eq(&self, other: &Self) -> bool {
                self.$field.id == other.$field.id
            }
        }

        impl Eq for $name {}

        impl std::hash::Hash for $name {
            fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
                self.$field.id.hash(state);
            }
        }

        #[pymethods]
        impl $name {
            fn parent<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
            ) -> PyResult<Option<Bound<'py, PyAny>>> {
                self.$field.read(txn, |node| {
                    node.parent()
                        .map(|id| xml_node(py, node.txn(), id, &self.$field))
                        .transpose()
                })
            }

            fn get_string(&self, txn: &Transaction) -> PyResult<String> {
                self.$field.to_xml(txn)
            }

            fn len(&self, txn: &Transaction) -> PyResult<u32> {
                self.$field.read(txn, |node| Ok(node.len()))
            }

            fn observe(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
                self.$field.subscribe(py, false, f)
            }

            fn observe_deep(&self, py: Python<'_>, f: Py<PyAny>) -> PyResult<Py<Subscription>> {
                self.$field.subscribe(py, true, f)
            }

            $($methods)*
        }
    };
}

macro_rules! impl_xml_container {
    ($name:ident, $field:ident, $($methods:tt)*) => {
        impl_xml!($name, $field,
            fn get<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
                index: u32,
            ) -> PyResult<Bound<'py, PyAny>> {
                self.$field.read(txn, |node| {
                    let child = node.get(index).ok_or_else(|| PyIndexError::new_err(index))?;
                    xml_child(py, node.txn(), child, &self.$field)
                })
            }

            fn children<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
            ) -> PyResult<Vec<Bound<'py, PyAny>>> {
                self.$field.read(txn, |node| {
                    node.iter()
                        .map(|child| xml_child(py, node.txn(), child, &self.$field))
                        .collect()
                })
            }

            fn remove_range(&self, txn: &Transaction, index: u32, len: u32) -> PyResult<()> {
                self.$field.remove_children(txn, index, len)
            }

            fn insert_str(&self, txn: &Transaction, index: u32, text: &str) -> PyResult<XmlText> {
                let child = self.$field.insert_nested(txn, index, None, None)?;
                if !text.is_empty() {
                    child.insert_text(txn, 0, text)?;
                }
                Ok(XmlText::from_node(child))
            }

            fn insert_element_prelim(
                &self,
                txn: &Transaction,
                index: u32,
                tag: &str,
            ) -> PyResult<XmlElement> {
                Ok(XmlElement::from_node(self.$field.insert_nested(txn, index, Some(tag), None)?))
            }

            $($methods)*
        );
    };
}

macro_rules! impl_xml_attributed {
    ($base:ident, $name:ident, $field:ident, $($methods:tt)*) => {
        $base!($name, $field,
            fn attributes<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
            ) -> PyResult<Vec<(String, Bound<'py, PyAny>)>> {
                self.$field.read(txn, |node| {
                    node.attrs()
                        .map(|(key, value)| Ok((key.to_owned(), self.$field.value(py, node.txn(), value)?)))
                        .collect()
                })
            }

            fn attribute<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
                name: &str,
            ) -> PyResult<Option<Bound<'py, PyAny>>> {
                self.$field.read(txn, |node| {
                    node.attr(name).map(|value| self.$field.value(py, node.txn(), value)).transpose()
                })
            }

            fn insert_attribute(
                &self,
                txn: &Transaction,
                name: &str,
                value: Bound<'_, PyAny>,
            ) -> PyResult<()> {
                self.$field.set_attr(txn, name, &value)
            }

            fn remove_attribute(&self, txn: &Transaction, name: &str) -> PyResult<()> {
                self.$field.write(txn, |mut node| {
                    node.remove_attr(name);
                    Ok(())
                })
            }

            fn siblings<'py>(
                &self,
                py: Python<'py>,
                txn: &Transaction,
            ) -> PyResult<Vec<Bound<'py, PyAny>>> {
                self.$field.read(txn, |node| {
                    let txn = node.txn();
                    let Some(parent) = node.parent().and_then(|id| txn.node(id)) else {
                        return Ok(Vec::new());
                    };
                    parent.iter()
                        .filter_map(Out::node_id)
                        .filter(|id| id != &self.$field.id)
                        .map(|id| xml_node(py, txn, id, &self.$field))
                        .collect()
                })
            }

            $($methods)*
        );
    };
}

impl_xml_container!(XmlFragment, fragment,);

impl_xml_attributed!(impl_xml_container, XmlElement, element,
    fn tag(&self, txn: &Transaction) -> PyResult<Option<String>> {
        self.element.read(txn, |node| Ok(node.name().map(ToString::to_string)))
    }
);

impl_xml_attributed!(impl_xml, XmlText, text,
    #[pyo3(signature = (txn, index, text, attrs=None))]
    fn insert(
        &self, txn: &mut Transaction, index: u32, text: &str, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<()> {
        Text::from_node(self.text.clone()).insert(txn, index, text, attrs)
    }

    #[pyo3(signature = (txn, index, embed, attrs=None))]
    fn insert_embed(
        &self, txn: &mut Transaction, index: u32, embed: Bound<'_, PyAny>,
        attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<()> {
        Text::from_node(self.text.clone()).insert_embed(txn, index, embed, attrs)
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_array_prelim(
        &self, txn: &Transaction, index: u32, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Array> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        Ok(Array::from_node(self.text.insert_nested(txn, index, None, attrs.as_ref())?))
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_map_prelim(
        &self, txn: &Transaction, index: u32, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Map> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        Ok(Map::from_node(self.text.insert_nested(txn, index, None, attrs.as_ref())?))
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_text_prelim(
        &self, txn: &Transaction, index: u32, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<Text> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        Ok(Text::from_node(self.text.insert_nested(txn, index, None, attrs.as_ref())?))
    }

    #[pyo3(signature = (txn, index, attrs=None))]
    fn insert_xmltext_prelim(
        &self, txn: &Transaction, index: u32, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<XmlText> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        Ok(Self::from_node(self.text.insert_nested(txn, index, None, attrs.as_ref())?))
    }

    #[pyo3(signature = (txn, index, tag, attrs=None))]
    fn insert_xmlelement_prelim(
        &self, txn: &Transaction, index: u32, tag: &str, attrs: Option<Bound<'_, PyIterator>>,
    ) -> PyResult<XmlElement> {
        let attrs = attrs.map(py_to_attrs).transpose()?;
        Ok(XmlElement::from_node(self.text.insert_nested(txn, index, Some(tag), attrs.as_ref())?))
    }

    fn remove_range(&self, txn: &Transaction, index: u32, len: u32) -> PyResult<()> {
        self.text.remove_children(txn, index, len)
    }

    fn format(
        &self, txn: &mut Transaction, index: u32, len: u32, attrs: Bound<'_, PyIterator>,
    ) -> PyResult<()> {
        Text::from_node(self.text.clone()).format(txn, index, len, attrs)
    }

    fn diff<'py>(&self, py: Python<'py>, txn: &mut Transaction) -> PyResult<Bound<'py, PyList>> {
        Text::from_node(self.text.clone()).diff(py, txn)
    }
);
