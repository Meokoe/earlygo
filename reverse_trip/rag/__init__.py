import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from statistics import mean
from time import perf_counter

import chromadb
import httpx
from chromadb.errors import NotFoundError
from pydantic import HttpUrl

from reverse_trip.chains import llm
from reverse_trip.models import EvidenceHit, EvidenceRequest, EvidenceResult, Model, Trigger


class Document(Model):
    id: str
    trigger: Trigger
    area: str
    entity: str
    title: str
    url: HttpUrl
    snippet: str
    retrieved_at: datetime
    published_at: str | None = None
    historical: bool = False


class Rewrite(Model):
    query: str


class Rag:
    def __init__(self, settings, *, offline=False):
        self.settings = settings
        self.offline = offline
        self.path = settings.storage / "evidence"
        self.collection = None
        self.encoder = None
        self.embeddings = None
        self.encoder_lock = asyncio.Lock()
        self.embedding_lock = asyncio.Lock()

    async def embed(self, items):
        from fastembed import TextEmbedding
        async with self.embedding_lock:
            if self.embeddings is None:
                local = self.settings.storage / "models" / "embedding"
                self.embeddings = await asyncio.to_thread(TextEmbedding, model_name="BAAI/bge-small-zh-v1.5",
                    cache_dir=str(self.settings.storage / "models"), threads=2,
                    local_files_only=self.offline,
                    specific_model_path=str(local) if (local / "model_optimized.onnx").is_file() else None)
        return await asyncio.to_thread(lambda: [item.tolist() for item in self.embeddings.embed(items)])

    def index(self, create=False):
        if self.collection is None:
            if not self.path.exists() and not create:
                return None
            client = chromadb.PersistentClient(path=str(self.path),
                                              settings=chromadb.config.Settings(anonymized_telemetry=False))
            if create:
                self.collection = client.get_or_create_collection("trip_evidence", embedding_function=None)
            else:
                try:
                    self.collection = client.get_collection("trip_evidence", embedding_function=None)
                except NotFoundError:
                    return None
        return self.collection

    async def ingest(self, path):
        docs = [Document.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not docs or len({doc.id for doc in docs}) != len(docs):
            raise ValueError("语料应包含唯一文档 ID")
        vectors = await self.embed([f"{doc.entity} {doc.title} {doc.snippet}" for doc in docs])
        collection = self.index(create=True)
        collection.upsert(ids=[doc.id for doc in docs], documents=[doc.snippet for doc in docs], embeddings=vectors,
                          metadatas=[{"trigger": doc.trigger, "area": doc.area, "entity": doc.entity,
                                      "historical": doc.historical, "record": doc.model_dump_json()} for doc in docs])
        return {trigger: sum(doc.trigger == trigger for doc in docs)
                for trigger in ("hotel_rank", "transfer_risk", "hotel_feasibility")}

    async def rewrite(self, request):
        related = {"hotel_rank": "房间清洁度 安静 步行 距离入口",
                   "transfer_risk": "首末班 运营时间 候车 接驳 上车点",
                   "hotel_feasibility": "行李寄存 前台 办理入住 提前到店"}
        query = " ".join(dict.fromkeys((*request.keywords, *request.criteria, related[request.trigger])))
        if self.offline or not self.settings.openai_key:
            return query
        try:
            async with asyncio.timeout(1.5):
                rewriter = llm().with_structured_output(Rewrite, method="function_calling")
                result = await rewriter.ainvoke([("system", "将输入改写为中文检索词。保留酒店、交通枢纽和线路名称。"),
                                                 ("human", query)])
            return f"{query} {result.query}" if result else query
        except Exception:
            return query

    async def rerank(self, query, docs):
        url = None if self.offline else os.getenv("RERANK_URL")
        model = "BAAI/bge-reranker-base" if self.offline else os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")
        items = [f"{doc.entity} {doc.snippet}" for doc in docs]
        if url:
            headers = {"Authorization": f"Bearer {os.environ['RERANK_API_KEY']}"} if os.getenv("RERANK_API_KEY") else {}
            async with httpx.AsyncClient(headers=headers, timeout=4) as client:
                response = await client.post(url, json={"model": model, "query": query, "documents": items})
                response.raise_for_status()
                return [(float(row["relevance_score"]), docs[row["index"]]) for row in response.json()["results"]]
        async with self.encoder_lock:
            if self.encoder is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                local = self.settings.storage / "models" / "reranker"
                self.encoder = await asyncio.to_thread(TextCrossEncoder, model_name=model,
                    cache_dir=str(self.settings.storage / "models"), threads=2,
                    local_files_only=self.offline,
                    specific_model_path=str(local) if model == "BAAI/bge-reranker-base" and
                    (local / "onnx" / "model.onnx").is_file() else None)
        scores = await asyncio.to_thread(lambda: list(self.encoder.rerank(query, items)))
        return list(zip(map(float, scores), docs))

    async def retrieve(self, request):
        if not self.index():
            return EvidenceResult(node_ids=request.node_ids, status="unavailable")
        try:
            query = await self.rewrite(request)
            embedding = (await self.embed([query]))[0]
            ranked = await self._ranked_documents(request, query, embedding)
            hits = tuple(EvidenceHit(trigger=doc.trigger, title=doc.title, source_url=str(doc.url), snippet=doc.snippet,
                                     entity_id=doc.entity, relevance_score=score, score_kind="cross_encoder",
                                     retrieved_at=doc.retrieved_at, published_at=doc.published_at)
                         for score, doc in ranked)
            return EvidenceResult(node_ids=request.node_ids, status="ok" if hits else "no_evidence", hits=hits,
                                  deep_link=hits[0].source_url if hits else None)
        except Exception:
            return EvidenceResult(node_ids=request.node_ids, status="unavailable")

    async def _ranked_documents(self, request, query, embedding, *, filter_area=True, filter_entity=True):
        conditions = [{"trigger": request.trigger}, {"historical": False}]
        if filter_area:
            if not request.area_ids:
                return []
            conditions.append({"area": {"$in": list(request.area_ids)}})
        result = self.collection.query(query_embeddings=[embedding], n_results=20, where={"$and": conditions},
                                       include=["metadatas"])
        docs = {}
        for row in result["metadatas"][0]:
            doc = Document.model_validate_json(row["record"])
            bound_entity = (doc.entity in request.entity_ids or any(doc.entity in word for word in request.keywords)
                            or (request.trigger == "transfer_risk" and doc.entity == "*"))
            if (bound_entity or not filter_entity) and len(doc.snippet) >= 10:
                docs.setdefault(doc.snippet, doc)
        if not docs:
            return []
        ranked = await self.rerank(query, list(docs.values()))
        return sorted(ranked, key=lambda pair: pair[0], reverse=True)[:request.top_k]

    async def _filter_control(self):
        request = EvidenceRequest(trigger="hotel_feasibility", node_ids=("negative",), area_ids=("0591",),
                                  entity_ids=(), keywords=("武夷山嘉元千禧度假酒店",), criteria=("寄存",))
        if not self.index():
            return {"status": "unavailable"}
        try:
            query = await self.rewrite(request)
            embedding = (await self.embed([query]))[0]
            scope = self.collection.get(where={"$and": [{"trigger": request.trigger}, {"historical": False}]},
                                        include=["metadatas"])
            coverage = {}
            for metadata in scope["metadatas"]:
                area = metadata["area"]
                coverage[area] = coverage.get(area, 0) + 1
            runs = {}
            for name, area, entity in (("production", True, True), ("entity_off", True, False),
                                        ("area_off", False, True), ("both_off", False, False)):
                ranked = await self._ranked_documents(request, query, embedding, filter_area=area, filter_entity=entity)
                runs[name] = {"hits": len(ranked), "cross_area_hits": sum(doc.area not in request.area_ids for _, doc in ranked),
                              "documents": [{"id": doc.id, "area": doc.area, "entity": doc.entity, "source_url": str(doc.url)}
                                            for _, doc in ranked]}
            return {"status": "ok", "trigger": request.trigger, "query": query, "requested_areas": request.area_ids,
                    "top_k": request.top_k, "active_documents_by_area": coverage, "runs": runs}
        except Exception:
            return {"status": "unavailable"}

    async def evaluate(self):
        cases = (
            ("hotel_rank", "0599", "武夷山大红袍山庄", "景区主入口距离", "dahongpaoresort.cn"),
            ("hotel_rank", "0599", "武夷山幔悦精选度假酒店", "干净 临近景区入口", "4984476"),
            ("hotel_feasibility", "0599", "武夷山嘉元千禧度假酒店", "行李寄存", "35532078"),
            ("hotel_feasibility", "0599", "武夷山山水悦酒店", "免费行李寄存", "1989411"),
            ("transfer_risk", "0591", "福州滨海快线", "末班车始发", "5085104"),
            ("transfer_risk", "0591", "福州长乐机场", "T2 接驳", "5373157"),
        )
        ranks, times, unavailable = [], [], 0
        for trigger, area, entity, query, expected in cases:
            started = perf_counter()
            result = await self.retrieve(EvidenceRequest(trigger=trigger, node_ids=("eval",), area_ids=(area,),
                                                         entity_ids=(), keywords=(entity,), criteria=(query,)))
            times.append((perf_counter() - started) * 1000)
            unavailable += result.status == "unavailable"
            ranks.append(next((rank for rank, hit in enumerate(result.hits, 1) if expected in hit.source_url), 0))
        control = await self._filter_control()
        return {"cases": len(cases), "unavailable": unavailable,
                "hit_at_3": mean(rank > 0 for rank in ranks) if not unavailable else None,
                "mrr": mean(1 / rank if rank else 0 for rank in ranks) if not unavailable else None,
                "cross_area_hits": control["runs"]["production"]["cross_area_hits"] if control["status"] == "ok" else None,
                "mean_latency_ms": round(mean(times), 1), "filter_control": control}


SEED_PATH = Path(__file__).with_name("seed.jsonl")
