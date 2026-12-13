"""Two-level answer cache.

L1  exact:    in-process LRU + TTL on (question moment, normalised question). Microseconds.
L2  semantic: RedisVL SemanticCache on Redis 8 (search module). A paraphrase ("Are the buses booked?" after
              "Did we actually reserve the buses?") is served without a model call.

Accuracy guards: an entry is only reused for the SAME question moment (qid tag: same viewer, task and
clock) and the SAME routed steps (intents tag), under a strict cosine distance. Only answers that passed
verify and prepared no drafts are stored. TTL 1 hour.
Fault tolerance: Redis behind the 'redis' circuit breaker; if Redis or the embedding call is down the
semantic level is skipped and L1 still works.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import OrderedDict

from . import llm
from . import resilience as rz

REDIS_URL = os.environ.get("CHIEF_REDIS_URL", "redis://localhost:6379")
INDEX = "chief-semcache"
DIM = 768
THRESHOLD = float(os.environ.get("CHIEF_SEMCACHE_DISTANCE", "0.2"))
TTL = 3600


def norm_q(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9%]+", text.lower()))


def embed_query(text: str) -> list[float]:
    return llm.embed([text], "RETRIEVAL_QUERY", DIM)[0]


class ExactCache:
    def __init__(self, size: int = 512, ttl: float = TTL):
        self.size, self.ttl = size, ttl
        self.items: OrderedDict = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            item = self.items.get(key)
            if item and time.time() - item[0] < self.ttl:
                self.items.move_to_end(key)
                return item[1]
            return None

    def put(self, key, value):
        with self.lock:
            self.items[key] = (time.time(), value)
            self.items.move_to_end(key)
            while len(self.items) > self.size:
                self.items.popitem(last=False)

    def clear(self):
        with self.lock:
            self.items.clear()


class AnswerCache:
    def __init__(self, enabled: bool = True):
        self.l1 = ExactCache()
        self.enabled = enabled and os.environ.get("CHIEF_SEMCACHE", "on") != "off"
        self._sem = None
        self.error: str | None = None
        self.hits = {"exact": 0, "semantic": 0}
        self.misses = 0
        self._lock = threading.Lock()

    # -- RedisVL, created lazily so startup never waits on Redis or Gemini --
    def _semantic(self):
        if not self.enabled:
            return None
        if self._sem is not None:
            return self._sem
        with self._lock:
            if self._sem is None:
                def make():
                    from redisvl.extensions.cache.llm import SemanticCache
                    from redisvl.utils.vectorize import CustomVectorizer
                    vec = CustomVectorizer(embed=embed_query)
                    return SemanticCache(name=INDEX, redis_url=REDIS_URL, distance_threshold=THRESHOLD, ttl=TTL,
                                         vectorizer=vec,
                                         filterable_fields=[{"name": "qid", "type": "tag"},
                                                            {"name": "intents", "type": "tag"}])
                try:
                    self._sem, _ = rz.call("redis", make, attempts=1)
                    self.error = None
                except Exception as err:  # noqa: BLE001
                    self.error = f"semantic cache off: {str(err)[:140]}"
        return self._sem

    @staticmethod
    def _filter(qid: str, intents: list[str]):
        from redisvl.query.filter import Tag
        return (Tag("qid") == qid) & (Tag("intents") == ",".join(sorted(intents)))

    def get(self, qid: str, question: str, intents: list[str], vector: list[float] | None) -> tuple[dict | None, str]:
        hit = self.l1.get((qid, norm_q(question)))
        if hit:
            self.hits["exact"] += 1
            return hit, "exact"
        sem = self._semantic()
        if sem is not None and vector is not None:
            try:
                res, _ = rz.call("redis", lambda: sem.check(vector=vector, num_results=1,
                                                          filter_expression=self._filter(qid, intents),
                                                          return_fields=["prompt", "response", "metadata", "vector_distance"]),
                                 attempts=1)
                if res:
                    value = json.loads(res[0]["response"])
                    value["matched"] = res[0].get("prompt")
                    value["distance"] = round(float(res[0].get("vector_distance", 0)), 4)
                    self.hits["semantic"] += 1
                    return value, "semantic"
            except Exception as err:  # noqa: BLE001
                self.error = f"semantic lookup failed: {str(err)[:140]}"
        if vector is not None:
            self.misses += 1
        return None, "miss"

    def put(self, qid: str, question: str, intents: list[str], vector: list[float] | None, value: dict):
        self.l1.put((qid, norm_q(question)), value)
        sem = self._semantic()
        if sem is not None and vector is not None:
            try:
                rz.call("redis", lambda: sem.store(prompt=question, response=json.dumps(value), vector=vector,
                                                   filters={"qid": qid, "intents": ",".join(sorted(intents))}),
                        attempts=1)
            except Exception as err:  # noqa: BLE001
                self.error = f"semantic store failed: {str(err)[:140]}"

    def clear(self):
        self.l1.clear()
        sem = self._semantic()
        if sem is not None:
            try:
                sem.clear()
            except Exception:  # noqa: BLE001
                pass

    def stats(self) -> dict:
        return {"exact_entries": len(self.l1.items), "hits": dict(self.hits), "misses": self.misses,
                "semantic": "on" if self._sem is not None else ("off" if not self.enabled else "not started"),
                "redis": REDIS_URL, "index": INDEX, "distance_threshold": THRESHOLD, "error": self.error}
