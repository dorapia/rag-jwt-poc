"""적재: data/docs 의 문서 → 청킹 → 임베딩 → SQLite(sqlite-vec). 실행할 때마다 DB 를 새로 만든다."""
from __future__ import annotations

import json
import re

import rag

SCHEMA = f"""
create table documents (id integer primary key, title text not null, file text not null);
create table chunks (
    id integer primary key,
    doc_id integer not null references documents(id),
    chunk_index integer not null,
    text text not null
);
create virtual table vec_chunks using vec0(
    chunk_id integer primary key,
    embedding float[{rag.EMBED_DIM}] distance_metric=cosine
);
"""

SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def split_units(text: str, max_len: int) -> list[str]:
    """문장 단위로 나눈다. 너무 긴 문장은 max_len 글자씩 자른다."""
    units = []
    for sentence in SENTENCE_END.split(text):
        sentence = sentence.strip()
        while len(sentence) > max_len:
            units.append(sentence[:max_len])
            sentence = sentence[max_len:]
        if sentence:
            units.append(sentence)
    return units


def chunk_text(text: str, size: int = rag.CHUNK_SIZE, overlap: int = rag.CHUNK_OVERLAP) -> list[str]:
    """문장을 이어 붙여 약 size 글자짜리 청크를 만든다. 이웃 청크는 overlap 글자 이내로 겹친다."""
    chunks: list[str] = []
    current: list[str] = []
    for unit in split_units(" ".join(text.split()), size - overlap):
        if current and sum(len(u) + 1 for u in current) + len(unit) > size:
            chunks.append(" ".join(current))
            keep: list[str] = []
            for prev in reversed(current):
                if sum(len(u) + 1 for u in keep) + len(prev) > overlap:
                    break
                keep.insert(0, prev)
            current = keep
        current.append(unit)
    if current:
        chunks.append(" ".join(current))
    return chunks


def main() -> None:
    docs = json.loads(rag.DOCS_PATH.read_text(encoding="utf-8"))
    rag.DB_PATH.unlink(missing_ok=True)
    conn = rag.connect()
    conn.executescript(SCHEMA)
    with conn:
        for doc in docs:
            chunks = chunk_text((rag.DOCS_DIR / doc["file"]).read_text(encoding="utf-8").replace("#", " "))
            conn.execute("insert into documents values (?, ?, ?)", (doc["id"], doc["title"], doc["file"]))
            for i, (chunk, vector) in enumerate(zip(chunks, rag.embed_passages(chunks))):
                cur = conn.execute(
                    "insert into chunks(doc_id, chunk_index, text) values (?, ?, ?)", (doc["id"], i, chunk)
                )
                conn.execute("insert into vec_chunks values (?, ?)", (cur.lastrowid, rag.to_blob(vector)))
            print(f'{doc["dept"]:8} L{doc["level"]} {doc["title"]}: 청크 {len(chunks)}개')
    total = conn.execute("select count(*) from chunks").fetchone()[0]
    conn.close()
    print(f"RESULT=문서 {len(docs)}건, 청크 {total}개")


if __name__ == "__main__":
    main()
