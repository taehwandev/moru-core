"""Partition ordered IDs for the Figma nodes query."""

import urllib.parse

from figma_native_probe import extraction_rows


def chunk_node_ids(
    node_ids: list[str],
    max_batch_size: int = 100,
    max_query_chars: int = 7000,
) -> list[list[str]]:
    if not node_ids:
        return []
    sizes = extraction_rows(
        "figma-nodes-partition", [node_ids, max_batch_size, max_query_chars], __file__
    )
    chunks: list[list[str]] = []
    if (sizes is not None
            and all(type(size) is int and 1 <= size <= max(1, max_batch_size) for size in sizes)
            and sum(sizes) == len(node_ids)):
        offset = 0
        for size in sizes:
            chunks.append(node_ids[offset:offset + size])
            offset += size
        return chunks

    current: list[str] = []
    for node_id in node_ids:
        candidate = [*current, node_id]
        encoded_length = len(urllib.parse.urlencode({"ids": ",".join(candidate)}))
        if current and (len(candidate) > max_batch_size or encoded_length > max_query_chars):
            chunks.append(current)
            current = [node_id]
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks
