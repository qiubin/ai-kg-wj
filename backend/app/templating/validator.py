"""Runtime validation and self-healing for LLM extraction output.

Validates the LLM's JSON against the compiled template schema with jsonschema
and returns field-level errors. The caller can feed those errors back to the
model (repair_prompt) for one self-healing retry instead of failing the whole
extraction.
"""

from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError


class SchemaValidator:
    def __init__(self, compiled_schema: dict[str, Any] | None = None):
        self.compiled_schema = compiled_schema
        self._validator: Draft202012Validator | None = None
        if compiled_schema:
            self._validator = Draft202012Validator(compiled_schema.get("schema") or compiled_schema)

    def validate(self, data: dict[str, Any]) -> list[dict[str, str]]:
        """Validate parsed data; returns [] when valid, else field-level errors.

        Each error: {"path": "properties.genericName", "message": "..."}
        """
        if self._validator is None:
            return []
        errors = list(self._validator.iter_errors(data))
        return [self._format_error(err) for err in errors[:20]]

    @staticmethod
    def _format_error(error: ValidationError) -> dict[str, str]:
        path = ".".join(str(p) for p in error.absolute_path) or "$"
        message = error.message
        if error.validator == "required":
            missing = list(error.schema.get("required", []))
            message = f"缺少必填字段: {', '.join(missing)}"
        elif error.validator == "enum":
            message = f"取值必须为: {error.schema.get('enum')}"
        elif error.validator == "maxLength":
            message = f"长度不能超过 {error.schema.get('maxLength')} 字符"
        return {"path": path, "message": message}

    @staticmethod
    def repair_prompt(errors: list[dict[str, str]]) -> str:
        """Build a corrective instruction for the LLM from validation errors."""
        if not errors:
            return ""
        lines = [
            "上一次输出未通过字段校验，请根据以下错误修正后重新输出完整的 JSON（不要省略其他字段）："
        ]
        for err in errors:
            lines.append(f"- 字段 {err['path']}: {err['message']}")
        return "\n".join(lines)

    @staticmethod
    def parse_llm_json(result_text: str) -> dict[str, Any]:
        """Robustly extract a JSON object from LLM output (strict mode should
        make this trivial, but defense in depth for fallback paths)."""
        text = result_text.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].strip().lower() in {"```", "```json"}:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        def as_object(candidate: str) -> dict[str, Any] | None:
            try:
                data = json.loads(candidate)
                # Some providers wrap structured output as a JSON string.
                if isinstance(data, str):
                    data = json.loads(data)
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, TypeError):
                return None
            return None

        parsed = as_object(text)
        if parsed is not None:
            return parsed

        # Do not slice from the first opening brace to the last closing brace:
        # reasoning/prose can contain unrelated braces or multiple objects.
        # raw_decode finds the first complete, syntactically valid object.
        decoder = json.JSONDecoder()
        for start, char in enumerate(text):
            if char != "{":
                continue
            try:
                data, _ = decoder.raw_decode(text[start:])
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data
        raise ValueError("LLM 输出不是合法 JSON 对象")
