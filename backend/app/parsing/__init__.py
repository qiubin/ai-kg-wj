"""Document parsing engine layer (L1).

Parses PDF / Word / text into a normalized "document tree" contract so that
downstream chunking and LLM extraction see headings, tables and reading order
instead of a flat text blob. Engines are pluggable and routed by file type
with quality-based fallback.
"""

from app.parsing.base import ParseEngine, ParseResult, ParseBlock
from app.parsing.router import ParseRouter

__all__ = ["ParseEngine", "ParseResult", "ParseBlock", "ParseRouter"]
