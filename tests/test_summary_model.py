import io
import json
import zipfile
from copy import deepcopy

from video_reader.summary_model import normalize_summary, mindmap_tree, xmind_bytes


LEGACY = {"title": "產品測試安排", "one_sentence": "討論視頻測試。",
          "key_points": ["先測試長音頻。"], "detailed_summary": "保留完整逐字稿。",
          "important_information": ["最長120分鐘。"], "action_items": ["準備測試視頻。"]}


def test_legacy_summary_is_read_only_and_complete():
    original = deepcopy(LEGACY)
    result = normalize_summary(LEGACY)
    assert LEGACY == original
    assert all(result[key] == value for key, value in LEGACY.items())
    assert result["topics"][0]["overview"] == LEGACY["detailed_summary"]
    tree = mindmap_tree(result)
    text = json.dumps(tree, ensure_ascii=False)
    for value in LEGACY["key_points"]:
        assert value in text


def test_topics_and_details_survive_xmind_export():
    summary = {**LEGACY, "topics": [{"title": "長音頻測試", "overview": "驗證完整性。",
                "points": [{"title": "準備視頻", "details": "使用真實兩小時視頻。"}]}]}
    result = normalize_summary(summary)
    tree = mindmap_tree(result)
    with zipfile.ZipFile(io.BytesIO(xmind_bytes(tree))) as archive:
        assert set(archive.namelist()) == {"content.json", "metadata.json", "manifest.json"}
        sheet = json.loads(archive.read("content.json"))[0]
        assert sheet["rootTopic"]["title"] == summary["title"]
        content = archive.read("content.json").decode()
        assert LEGACY["key_points"][0] in content
        assert "長音頻測試" not in content
        ids = []
        def walk(node):
            ids.append(node["id"])
            for child in node.get("children", {}).get("attached", []):
                walk(child)
        walk(sheet["rootTopic"])
        assert len(ids) == len(set(ids))
        assert json.loads(archive.read("metadata.json"))["dataStructureVersion"] == "2"


def test_no_invented_action_items():
    summary = normalize_summary({**LEGACY, "action_items": [], "important_information": []})
    assert "行動事項" not in [n["title"] for n in mindmap_tree(summary)["children"]]


def test_mindmap_only_shows_short_core_arguments():
    core = "已建立本地評測平台，集中管理測試案例、模型版本、執行結果及評估報告。"
    tree = mindmap_tree({**LEGACY, "key_points": [core]})
    assert tree["details"] == ""
    assert len(tree["children"]) == 1
    branch = tree["children"][0]
    assert branch["title"] == "已建立本地評測平台"
    assert branch["details"] == core
    assert branch["children"] == []
