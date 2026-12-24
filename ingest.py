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
    section text not null,
    level integer not null,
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


def split_sections(markdown: str) -> list[tuple[str, int, str]]:
    """(절 제목, 절 등급, 본문) 목록. `## 제목 {등급:3}` 으로 그 절의 등급을 올린다. 표시가 없으면 1."""
    head, *parts = re.split(r"^## +", markdown, flags=re.M)
    sections = [("개요", 1, head.replace("#", " "))]
    for part in parts:
        title, _, body = part.partition("\n")
        mark = re.search(r"\s*\{등급:([123])\}\s*$", title)
        title = title[: mark.start()] if mark else title.strip()
        if "{" in title:
            raise ValueError(f"등급 표시 형식이 잘못됐습니다: {title}")  # 낮은 등급으로 새지 않게 멈춘다
        sections.append((title, int(mark.group(1)) if mark else 1, f"{title}. {body}"))
    return sections


def main() -> None:
    docs = json.loads(rag.DOCS_PATH.read_text(encoding="utf-8"))
    rows = []
    for doc in docs:
        markdown = (rag.DOCS_DIR / doc["file"]).read_text(encoding="utf-8")
        # 절을 넘어서 겹치지 않는다. 높은 등급 문장이 낮은 등급 청크에 섞이면 안 된다.
        chunks = [(title, level, c) for title, level, body in split_sections(markdown) for c in chunk_text(body)]
        rows.append((doc, chunks))
        print(f'{doc["dept"]:8} L{doc["level"]} {doc["title"]}: 청크 {len(chunks)}개')
    rag.DB_PATH.unlink(missing_ok=True)
    conn = rag.connect()
    conn.executescript(SCHEMA)
    with conn:
        for doc, chunks in rows:
            conn.execute("insert into documents values (?, ?, ?)", (doc["id"], doc["title"], doc["file"]))
            vectors = rag.embed_passages([f'{doc["title"]}. {c}' for _, _, c in chunks])
            for (section, level, chunk), vector in zip(chunks, vectors):
                cur = conn.execute(
                    "insert into chunks(doc_id, section, level, text) values (?, ?, ?, ?)",
                    (doc["id"], section, level, chunk),
                )
                conn.execute("insert into vec_chunks values (?, ?)", (cur.lastrowid, rag.to_blob(vector)))
    total = conn.execute("select count(*) from chunks").fetchone()[0]
    conn.close()
    print(f"RESULT=문서 {len(docs)}건, 청크 {total}개")


if __name__ == "__main__":
    main()
