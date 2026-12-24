"""Template engine layer (L2): Schema-First structured extraction.

Compiles knowledge/graph templates into strict JSON Schemas, validates LLM
output at runtime and generates self-healing repair instructions.
"""

from app.templating.schema_compiler import (
    compile_document_meta_schema,
    compile_graph_schema,
    compile_knowledge_schema,
)
from app.templating.v3_graph_schema import build_v3_graph_templates
from app.templating.validator import SchemaValidator

__all__ = [
    "build_v3_graph_templates",
    "compile_document_meta_schema",
    "compile_graph_schema",
    "compile_knowledge_schema",
    "SchemaValidator",
]
