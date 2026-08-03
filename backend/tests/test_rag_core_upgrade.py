import tempfile
import unittest
from pathlib import Path

from app.clients.parser_client import ParserClient
from app.core.config import Settings
from app.services.chunk_service import ChunkService


class KnowledgeCoreTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path, **overrides) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            chroma_path=root / "chroma",
            **overrides,
        )
        settings.ensure_dirs()
        return settings

    def test_parser_normalizes_pages_into_blocks_and_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            client = ParserClient(settings)

            artifact = client._normalize_response(
                {
                    "title": "指南",
                    "pages": [
                        {
                            "page_no": 1,
                            "text": "第一段\n\n第二段",
                            "tables": [[["药品", "剂量"], ["二甲双胍", "500mg"]]],
                        }
                    ],
                },
                Path("guide.pdf"),
            )

            self.assertEqual(artifact["metadata"]["parser_contract_version"], "zoe-cdss-knowledge-v1")
            self.assertEqual(artifact["quality"]["page_count"], 1)
            self.assertEqual(artifact["quality"]["table_count"], 1)
            self.assertEqual([block["type"] for block in artifact["blocks"]], ["text", "table"])
            self.assertEqual(artifact["blocks"][0]["page_no"], 1)
            self.assertIn("二甲双胍", str(artifact["blocks"][1]["table"]))

    def test_chunk_service_prefers_structured_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp), chunk_size=80, chunk_overlap=10)
            parsed = {
                "title": "指南",
                "markdown": "这个全文字段不应该覆盖结构化 blocks。",
                "blocks": [
                    {"type": "text", "page_no": 3, "section_title": "治疗", "text": "治疗建议：" + "二甲双胍。" * 20},
                    {"type": "table", "page_no": 4, "section_title": "用药表", "table": [["药品", "剂量"], ["二甲双胍", "500mg"]]},
                ],
            }

            chunks = ChunkService(settings).build_chunks(parsed, "糖尿病指南")

            self.assertTrue(any(chunk.content_type == "text" and chunk.page_no == 3 for chunk in chunks))
            table_chunks = [chunk for chunk in chunks if chunk.content_type == "table"]
            self.assertEqual(len(table_chunks), 1)
            self.assertEqual(table_chunks[0].page_no, 4)
            self.assertIn("[TABLE]", table_chunks[0].content)


if __name__ == "__main__":
    unittest.main()
