"""Read-time compatibility and editable Xmind export, without model calls."""
from __future__ import annotations
import io
import json
import re
import uuid
import zipfile


def normalize_summary(summary: dict) -> dict:
    if not isinstance(summary, dict):
        raise ValueError("總結格式無效")
    for key in ("title", "one_sentence", "detailed_summary"):
        if not isinstance(summary.get(key), str):
            raise ValueError("總結文字無效")
    for key in ("key_points", "important_information", "action_items"):
        if not isinstance(summary.get(key), list) or any(not isinstance(x, str) for x in summary[key]):
            raise ValueError("總結列表無效")
    if summary.get("topics") is not None:
        if not isinstance(summary["topics"], list):
            raise ValueError("主題列表無效")
        for topic in summary["topics"]:
            if (not isinstance(topic, dict) or any(not isinstance(topic.get(k), str) for k in ("title", "overview"))
                or not isinstance(topic.get("points"), list)):
                raise ValueError("主題無效")
            for point in topic["points"]:
                if not isinstance(point, dict) or any(not isinstance(point.get(k), str) for k in ("title", "details")):
                    raise ValueError("子重點無效")
    result = dict(summary)
    # Historical results stay intact on disk; their detailed text becomes one topic.
    if not result.get("topics"):
        result["topics"] = [{"title": "詳細內容", "overview": result.get("detailed_summary", ""), "points": []}]
    return result


def mindmap_tree(summary: dict) -> dict:
    summary = normalize_summary(summary)
    def node(title, details="", children=None):
        return {"title": title, "details": details, "children": children or []}
    # Existing results need no paid regeneration: use their first supported clause.
    # Full core statements are retained as Xmind notes, not visible paragraphs.
    core = summary["key_points"] or [topic["title"] for topic in summary["topics"]]
    branches = []
    for point in core:
        text = point.strip()
        if not text:
            continue
        label = re.split(r"[，,。；;\n]", text, maxsplit=1)[0].strip() or text
        label = label if len(label) <= 28 else label[:27] + "…"
        branches.append(node(label, text))
    return node(summary["title"], "", branches)


def xmind_bytes(tree: dict) -> bytes:
    """Modern Xmind JSON workbook format; independent stdlib implementation.

    Format reference: xmindltd/xmind-generator src/internal/serializer.ts.
    Details are editable topic notes, never discarded or shortened.
    """
    def topic(node):
        value = {"id": uuid.uuid4().hex, "class": "topic", "title": node["title"]}
        if node.get("details"):
            value["notes"] = {"plain": {"content": node["details"] + "\n"}}
        if node.get("children"):
            value["children"] = {"attached": [topic(x) for x in node["children"]]}
        return value
    root = topic(tree)
    root["structureClass"] = "org.xmind.ui.map.unbalanced"
    files = {
        "content.json": [{"id": uuid.uuid4().hex, "class": "sheet", "title": tree["title"], "rootTopic": root}],
        "metadata.json": {"creator": {"name": "DaoStore 視頻速讀"}, "dataStructureVersion": "2"},
        "manifest.json": {"file-entries": {"content.json": {}, "metadata.json": {}}}}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, json.dumps(value, ensure_ascii=False))
    return output.getvalue()
