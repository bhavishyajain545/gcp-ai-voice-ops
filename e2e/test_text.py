"""Offline checks of the text shaping between the model and the voice (no cloud calls)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice"))
os.environ.setdefault("ISSUER", "https://auth.example/realms/mcp")
from agent import sentences, speakable  # noqa: E402


def test_speakable_strips_markdown_and_urls():
    t = speakable("**Three pods** are `Running` in demo-apps. See https://console.example/approvals/A-1 for details.\n\n- one\n- two")
    assert "*" not in t and "`" not in t and "https://" not in t and "\n" not in t
    assert t.startswith("Three pods are Running in demo-apps.")


def test_speakable_drops_code_blocks():
    assert speakable("Done.\n```json\n{\"a\": 1}\n```") == "Done."


def test_empty_answer_still_says_something():
    assert speakable("```x```") == "I don't have an answer for that."


def test_sentences_split_for_streaming_tts():
    assert sentences("Two pods restarted. The last one at 10:02! Want logs?") == ["Two pods restarted.", "The last one at 10:02!", "Want logs?"]
