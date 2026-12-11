"""Canonical matching between course tags and knowledge-graph nodes."""

import difflib
import re

TAG_NOISE_RE = re.compile(r"[\s\u3000（）()【】\[\]{}·、,，.。:：;；\"'“”‘’\-—_/]+")


def tag_key(text):
    """Normalize whitespace, brackets and common punctuation for comparison."""
    return TAG_NOISE_RE.sub("", str(text or "")).lower()


def match_node(nodes, name_to_node, tag):
    """Match exact/normalized names first; reject ambiguous containment matches."""
    node = name_to_node.get(tag)
    if node:
        return node, "exact"
    key = tag_key(tag)
    if not key or len(key) < 2:
        return None, "no_match"
    candidates = []
    for candidate in nodes:
        candidate_key = tag_key(candidate["name"])
        if not candidate_key or len(candidate_key) < 2:
            continue
        if candidate_key == key:
            return candidate, "normalized"
        if candidate_key in key:
            candidates.append((candidate, "tag_contains_node", len(candidate_key) / len(key)))
        elif key in candidate_key:
            candidates.append((candidate, "node_contains_tag", len(key) / len(candidate_key)))
    if candidates:
        candidates.sort(key=lambda item: item[2], reverse=True)
        best, kind, score = candidates[0]
        if len(candidates) == 1 or score - candidates[1][2] >= 0.12:
            return best, kind
    best_node, best_ratio = None, 0.0
    for candidate in nodes:
        candidate_key = tag_key(candidate["name"])
        if not candidate_key:
            continue
        ratio = difflib.SequenceMatcher(None, key, candidate_key).ratio()
        if ratio > best_ratio:
            best_node, best_ratio = candidate, ratio
    if best_node is not None and best_ratio >= 0.86:
        return best_node, "similar"
    return None, "no_match"


def course_tag_links(db, course_id):
    """Return the teacher-maintained exact tag→node map for a course."""
    return {row["tag"]: {"graph_id": row["graph_id"], "node_id": row["node_id"]}
            for row in db.execute(
                "SELECT graph_id,node_id,tag FROM tag_node_links WHERE course_id=?",
                (course_id,))}


def resolve_tag_node(db, course_id, nodes, name_to_node, tag, links=None, node_by_id=None):
    """Prefer a valid manual course binding, otherwise use canonical matching."""
    if links is None:
        links = course_tag_links(db, course_id)
    link = links.get(tag)
    if link:
        node = (node_by_id or {}).get(link["node_id"])
        if node is not None:
            return node, "manual"
    return match_node(nodes, name_to_node, tag)
