"""Optional PostgreSQL/pgvector search over repository documentation only, not customer or business records."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
PATHS = (
    "docs/USER_GUIDE.md",
    "docs/ADMIN_GUIDE.md",
    "docs/INTEGRATION.md",
    "docs/LOGGING.md",
    "docs/PARALLEL_FORECAST.md",
    "docs/stock-safety.md",
    "docs/editions-and-ml.md",
)
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DIM = 384


@dataclass(frozen=True)
class Chunk:
    id: str
    path: str
    heading: str
    text: str


def flush(chunks, paragraphs, path, heading, serial):
    text = "\n".join(paragraphs).strip()
    paragraphs.clear()
    for i in range(0, len(text), 1800):
        serial += 1
        chunks.append(
            Chunk(
                f"{path}:{serial}", path, heading, heading + "\n" + text[i : i + 1800]
            )
        )
    return serial


def corpus(root=ROOT):
    chunks = []
    digest = hashlib.sha256()
    for path in PATHS:
        raw = (root / path).read_bytes()
        digest.update(path.encode() + b"\0" + raw + b"\0")
        heading = "Introduction"
        paragraphs = []
        serial = 0

        fenced = False
        for line in raw.decode("utf-8-sig").splitlines():
            if line.strip().startswith("```"):
                fenced = not fenced
            if not fenced and re.match(r"^#{1,6} ", line):
                serial = flush(chunks, paragraphs, path, heading, serial)
                heading = line.lstrip("# ").strip()
            elif line.strip():
                paragraphs.append(line)
        flush(chunks, paragraphs, path, heading, serial)
    return chunks, digest.hexdigest()


# Human-maintained bilingual lookup aliases for published Japanese labels; not generated inventory or sales data.
CATALOG_SOURCE = (
    "https://www.opendata.metro.tokyo.lg.jp/shijyou/2025/result_quantity_flower.csv"
)
ALIASES = {
    "スプレーバラ": "кустовая роза spray rose",
    "バラ": "роза rose",
    "スプレーカーネ": "кустовая гвоздика spray carnation",
    "カーネーション": "гвоздика carnation",
    "スプレー菊": "кустовая хризантема spray chrysanthemum",
    "輪菊": "крупная хризантема chrysanthemum",
    "小菊": "мелкая хризантема chrysanthemum",
    "ガーベラ": "гербера gerbera",
    "チューリップ": "тюльпан tulip",
    "アルストロメリア": "альстромерия alstroemeria",
    "トルコキキョウ": "эустома лизиантус lisianthus eustoma",
    "宿根かすみ草": "гипсофила gypsophila baby's breath",
    "ひまわり": "подсолнечник sunflower",
    "しゃくやく": "пион peony",
    "ダリア": "георгин dahlia",
    "フリージア": "фрезия freesia",
    "スイトピー": "душистый горошек sweet pea",
    "アイリス": "ирис iris",
    "鉄砲ゆり": "лилия lily",
    "すかしゆり": "лилия lily",
    "水仙": "нарцисс daffodil",
}
COLORS = {
    "(赤)": "красный red",
    "(白)": "белый white",
    "(黄)": "жёлтый yellow",
    "(ピ)": "розовый pink",
    "(紫)": "фиолетовый purple",
    "(複)": "разноцветный multicolor",
}


def catalog_corpus(path: Path):
    groups = defaultdict(lambda: {"rows": 0, "markets": set()})
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if (
                row["種別"] != "切花"
                or row["単位"] != "本"
                or row["販売方法"] != "相対"
            ):
                continue
            item = groups[row["品名"]]
            item["rows"] += 1
            item["markets"].add(row["花き市場ID"])
    if not groups:
        raise ValueError("No observed cut-flower labels")
    chunks = []
    for i, (name, data) in enumerate(sorted(groups.items()), 1):
        alias = next(
            (
                ALIASES[key]
                for key in sorted(ALIASES, key=len, reverse=True)
                if name.startswith(key)
            ),
            "",
        )
        colors = " ".join(v for key, v in COLORS.items() if key in name)
        text = f"{name} | {alias} {colors} | {data['rows']} observed records; {len(data['markets'])} wholesale markets"
        chunks.append(Chunk(f"tokyo:{i}", CATALOG_SOURCE, name, text))
    fingerprint = hashlib.sha256(
        path.read_bytes()
        + json.dumps([ALIASES, COLORS], ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return chunks, fingerprint


def vector_text(vector):
    values = [float(v) for v in vector]
    if (
        len(values) != DIM
        or not all(math.isfinite(v) for v in values)
        or not any(values)
    ):
        raise ValueError("Invalid embedding")
    return "[" + ",".join(format(x, ".9g") for x in values) + "]"


def validate_query(query):
    if (
        not isinstance(query, str)
        or not query.strip()
        or len(query) > 1000
        or "\0" in query
    ):
        raise ValueError("Query must contain 1–1000 characters and no NUL")
    return query.strip()


def lexical_terms(query):
    return " | ".join(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())[:64]))


def fuse(rankings, k=10):
    scores = defaultdict(float)
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, 1):
            scores[chunk_id] += 1 / (60 + rank)
    return sorted(scores, key=lambda key: (-scores[key], key))[:k]


def initialize(conn, chunks, sha, embedder):
    # Explicit command, isolated search schema; preserve older corpus versions.
    start = time.perf_counter()
    vectors = list(embedder.embed([c.text for c in chunks], batch_size=16))
    if len(vectors) != len(chunks):
        raise ValueError("Embedding count mismatch")
    fingerprint = hashlib.sha256(f"{sha}:{MODEL}:v1".encode()).hexdigest()
    with conn, conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        cur.execute("CREATE SCHEMA IF NOT EXISTS flora_search")
        cur.execute("""CREATE TABLE IF NOT EXISTS flora_search.chunks (
            corpus_id text NOT NULL, id text NOT NULL, path text NOT NULL, heading text NOT NULL,
            content text NOT NULL, embedding vector(384) NOT NULL,
            lex tsvector GENERATED ALWAYS AS (to_tsvector('russian'::regconfig, content) || to_tsvector('english'::regconfig,content)) STORED,
            PRIMARY KEY(corpus_id,id))""")
        cur.execute(
            "CREATE INDEX IF NOT EXISTS flora_search_lex_idx ON flora_search.chunks USING gin(lex)"
        )
        cur.executemany(
            """INSERT INTO flora_search.chunks(corpus_id,id,path,heading,content,embedding)
                          VALUES(%s,%s,%s,%s,%s,%s::vector) ON CONFLICT(corpus_id,id) DO NOTHING""",
            [
                (fingerprint, c.id, c.path, c.heading, c.text, vector_text(v))
                for c, v in zip(chunks, vectors, strict=True)
            ],
        )
        cur.execute(
            "SELECT count(*) FROM flora_search.chunks WHERE corpus_id=%s",
            (fingerprint,),
        )
        if cur.fetchone()[0] != len(chunks):
            raise RuntimeError("Corpus index incomplete")
    return fingerprint, time.perf_counter() - start


STRATEGIES = {
    "fts": ("fts",),
    "vector": ("vector",),
    "trigram": ("trigram",),
    "hybrid": ("fts", "vector"),
    "fts_trgm": ("fts", "trigram"),
    "vector_trgm": ("vector", "trigram"),
    "all_hybrid": ("fts", "vector", "trigram"),
}


def rank(conn, fingerprint, query, vector, k=10, strategy=None):
    query = validate_query(query)
    if not 1 <= k <= 50:
        raise ValueError("Invalid candidate limit")
    wanted = STRATEGIES[strategy] if strategy else ("fts", "vector", "trigram")
    rankings = {}
    latency = {}
    with conn.cursor() as cur:
        if "fts" in wanted:
            t = time.perf_counter()
            terms = lexical_terms(query)
            a = []
            if terms:
                cur.execute(
                    """WITH q AS (SELECT to_tsquery('russian',%s) || to_tsquery('english',%s) AS v)
                   SELECT id FROM flora_search.chunks,q WHERE corpus_id=%s AND lex @@ q.v
                   ORDER BY ts_rank_cd(lex,q.v) DESC,id LIMIT %s""",
                    (terms, terms, fingerprint, k),
                )
                a = [r[0] for r in cur.fetchall()]
            rankings["fts"] = a
            latency["fts"] = (time.perf_counter() - t) * 1000
        if "vector" in wanted:
            t = time.perf_counter()
            cur.execute(
                "SELECT id FROM flora_search.chunks WHERE corpus_id=%s ORDER BY embedding <=> %s::vector,id LIMIT %s",
                (fingerprint, vector_text(vector), k),
            )
            rankings["vector"] = [r[0] for r in cur.fetchall()]
            latency["vector"] = (time.perf_counter() - t) * 1000
        if "trigram" in wanted:
            t = time.perf_counter()
            trigram = []
            if query.strip():
                cur.execute(
                    """WITH scored AS (SELECT id,GREATEST(word_similarity(%s,content),similarity(%s,heading)) AS score
                    FROM flora_search.chunks WHERE corpus_id=%s)
                    SELECT id FROM scored WHERE score>0 ORDER BY score DESC,id LIMIT %s""",
                    (query, query, fingerprint, k),
                )
                trigram = [r[0] for r in cur.fetchall()]
            rankings["trigram"] = trigram
            latency["trigram"] = (time.perf_counter() - t) * 1000
    for name, components in STRATEGIES.items():
        if len(components) == 1 or (strategy and name != strategy):
            continue
        t = time.perf_counter()
        rankings[name] = fuse([rankings[c] for c in components], k)
        latency[name] = (
            sum(latency[c] for c in components) + (time.perf_counter() - t) * 1000
        )
    if strategy:
        return {strategy: rankings[strategy]}, {strategy: latency[strategy]}
    return rankings, latency


def evaluate(conn, fingerprint, chunks, embedder, queries):
    by_id = {c.id: c for c in chunks}
    t = time.perf_counter()
    vectors = list(embedder.embed([q["query"] for q in queries], batch_size=16))
    embedding_s = time.perf_counter() - t
    rows = []
    times = defaultdict(list)
    metrics = defaultdict(list)
    for q, vector in zip(queries, vectors, strict=True):
        rankings, latency = rank(conn, fingerprint, q["query"], vector, 10)
        relevant = {(p, h) for p, h in q["relevant"]}
        known = {(c.path, c.heading) for c in chunks}
        if not relevant or not relevant <= known:
            raise ValueError(f"Unresolved relevance: {q['id']}")
        result = {"id": q["id"], "language": q["language"], "relevant": q["relevant"]}
        for name, ids in rankings.items():
            # Score headings, not chunk multiplicity: duplicated chunks must not inflate recall.
            found = [(by_id[i].path, by_id[i].heading) for i in ids]
            m = {
                f"recall@{k}": len(set(found[:k]) & relevant) / len(relevant)
                for k in (3, 5, 10)
            }
            m["mrr@10"] = next(
                (1 / i for i, v in enumerate(found, 1) if v in relevant), 0
            )
            metrics[name].append(m)
            times[name].append(latency[name])
            result[name] = {"ids": ids, **m}
        rows.append(result)
    return {
        "queries": len(queries),
        "query_embedding_s": embedding_s,
        "metrics": {
            name: {
                **{key: sum(r[key] for r in group) / len(group) for key in group[0]},
                "median_ms": median(times[name]),
                "p95_ms": sorted(times[name])[math.ceil(0.95 * len(times[name])) - 1],
            }
            for name, group in metrics.items()
        },
        "per_query": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database", required=True)
    p.add_argument("--cache-dir", type=Path, required=True)
    p.add_argument(
        "--initialize",
        action="store_true",
        help="explicitly create the optional documentation search index",
    )
    p.add_argument(
        "--catalog-csv",
        type=Path,
        help="optional real Tokyo wholesale catalog; separate index from instructions",
    )
    p.add_argument("--query")
    p.add_argument("--top-k", type=int, choices=range(1, 11), default=10)
    p.add_argument(
        "--strategy",
        choices=(
            "fts",
            "vector",
            "hybrid",
            "trigram",
            "fts_trgm",
            "vector_trgm",
            "all_hybrid",
        ),
        help="override pilot-selected query strategy",
    )
    p.add_argument("--benchmark", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if bool(a.benchmark) != bool(a.out) or (a.out and a.out.exists()):
        p.error("benchmark requires a new --out path")
    if a.query and a.benchmark:
        p.error("choose query or benchmark")
    if a.query is not None:
        a.query = validate_query(a.query)
    from importlib.metadata import version

    import psycopg2
    from fastembed import TextEmbedding

    chunks, sha = catalog_corpus(a.catalog_csv) if a.catalog_csv else corpus()
    strategy = a.strategy or ("fts_trgm" if a.catalog_csv else "all_hybrid")
    need_model = (
        a.initialize or a.benchmark or (a.query and "vector" in STRATEGIES[strategy])
    )
    embedder = (
        TextEmbedding(model_name=MODEL, cache_dir=str(a.cache_dir), threads=2)
        if need_model
        else None
    )
    fingerprint = hashlib.sha256(f"{sha}:{MODEL}:v1".encode()).hexdigest()
    build_s = None
    with closing(psycopg2.connect(dbname=a.database, connect_timeout=10)) as conn:
        if a.initialize:
            fingerprint, build_s = initialize(conn, chunks, sha, embedder)
        if a.query:
            vec = (
                next(embedder.embed([a.query]))
                if "vector" in STRATEGIES[strategy]
                else None
            )
            ranking, _ = rank(conn, fingerprint, a.query, vec, strategy=strategy)
            by_id = {c.id: c for c in chunks}
            print(
                json.dumps(
                    [
                        {
                            "path": by_id[i].path,
                            "heading": by_id[i].heading,
                            "content": by_id[i].text,
                        }
                        for i in ranking[strategy][: a.top_k]
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        if a.benchmark:
            queries = json.loads(a.benchmark.read_text(encoding="utf-8"))
            result = evaluate(conn, fingerprint, chunks, embedder, queries)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT version(),(SELECT extversion FROM pg_extension WHERE extname=%s),(SELECT extversion FROM pg_extension WHERE extname=%s)",
                    ("vector", "pg_trgm"),
                )
                server, pgvector, pgtrgm = cur.fetchone()
            result.update(
                corpus_sha256=sha,
                documents=len(chunks),
                corpus_kind="public Tokyo labels" if a.catalog_csv else "documentation",
                source_csv_sha256=hashlib.sha256(a.catalog_csv.read_bytes()).hexdigest()
                if a.catalog_csv
                else None,
                model=MODEL,
                dimensions=DIM,
                index="exact cosine (not HNSW)",
                postgres=server,
                pgvector=pgvector,
                pg_trgm=pgtrgm,
                trigram_ranking="exact word_similarity and heading similarity",
                index_build_s=build_s,
                packages={
                    k: version(k)
                    for k in ("fastembed", "onnxruntime", "psycopg2-binary")
                },
            )
            with a.out.open("x", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            print(json.dumps(result["metrics"], indent=2))


if __name__ == "__main__":
    main()
