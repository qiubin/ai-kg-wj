"""基于公开病种词检索，篇名仅用于发现文献。不会向模型发送本地切片。"""

import asyncio
import re
from urllib.parse import quote

import httpx

from .catalog import TOPICS


async def discover(topic, provider, client, llm=None):
    seed = TOPICS[topic]["search"]
    term = seed
    warnings = []
    if llm:
        try:
            obj = await asyncio.wait_for(
                llm.chat_json(
                    f"Hypertrophic cardiomyopathy: {seed}",
                    system='Return JSON {"keywords":"..."} with 1 to 4 English search terms for the topic only. Omit disease name.',
                    max_tokens=120,
                ),
                timeout=22,
            )
            term = str(obj["keywords"]).strip()
            if not re.fullmatch(r"[a-zA-Z][a-zA-Z -]{1,55}", term):
                raise ValueError()
        except Exception:
            warnings.append("模型扩词未成功，已使用内置公开检索词。")
            term = seed
    query = "hypertrophic cardiomyopathy " + term

    async def lookup(name):
        try:
            if name == "Europe PMC":
                r = await client.get(
                    "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                    params={
                        "query": f'TITLE_ABS:"hypertrophic cardiomyopathy" AND ({term})',
                        "format": "json",
                        "pageSize": 8,
                    },
                )
                r.raise_for_status()
                return [
                    dict(
                        title=x["title"][:450],
                        year=str(x.get("pubYear", ""))[:4],
                        provider=name,
                        doi=x.get("doi") or "",
                        url="https://europepmc.org/article/" + quote(x["source"]) + "/" + quote(x["id"]),
                    )
                    for x in r.json()["resultList"]["result"]
                    if x.get("title") and x.get("id")
                ]
            r = await client.get(
                "https://api.crossref.org/works",
                params={"query.title": query, "rows": 8, "select": "DOI,title,published"},
            )
            r.raise_for_status()
            return [
                dict(
                    title=x["title"][0][:450],
                    year=str(x.get("published", {}).get("date-parts", [[""]])[0][0])[:4],
                    provider=name,
                    doi=x["DOI"],
                    url="https://doi.org/" + quote(x["DOI"]),
                )
                for x in r.json()["message"]["items"]
                if x.get("title") and x.get("DOI")
            ]
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            warnings.append(name + " 暂不可用，请稍后重试。")
            return []

    sources = ["Europe PMC", "Crossref"] if provider == "both" else [provider]
    results = await asyncio.gather(*(lookup(x) for x in sources))
    unique = {}
    for rows in results:
        for row in rows:
            unique.setdefault((row["doi"] or row["title"]).lower(), row)
    return dict(query=query, warnings=warnings, results=list(unique.values()))


def local_candidates(db, terms, doc_ids):
    """限定选中文档，按来源分别排序。重复篇名在覆盖率中只算一个来源。"""
    if not doc_ids:
        return []
    matches = {}
    with db.connect() as c:
        for row in c.execute(
            """
            SELECT c.id, c.doc_id, d.title, c.page_no, c.section_title, c.content
            FROM chunks c JOIN documents d ON d.id=c.doc_id
            WHERE c.doc_id IN (SELECT value FROM json_each(?))
            ORDER BY c.doc_id,c.chunk_index""",
            (db.json_dumps(doc_ids),),
        ):
            content = row["content"]
            low = content.lower()
            hits = [t for t in terms if t.lower() in low]
            if not hits:
                continue
            offset = min(low.index(t.lower()) for t in hits)
            start = max(0, offset - 130)
            record = dict(row)
            record.pop("content")
            record.update(quote=content[start : start + 480], terms=hits)
            matches.setdefault(row["doc_id"], []).append(record)
    return [r for group in matches.values() for r in sorted(group, key=lambda x: -len(x["terms"]))[:8]]
