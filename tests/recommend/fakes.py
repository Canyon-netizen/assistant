"""离线流式客户端：预设回复或按输入 id 返回固定评分。"""
import json
import threading


class StreamClient:
    model = "fake-model"

    def __init__(self, replies=None, *, scores=None, default_score=8.5, stop_event=None, stop_after=None):
        self.replies = None if replies is None else list(replies)
        self.scores = scores or {}
        self.default_score = default_score
        self.requests = []
        self.lock = threading.Lock()
        self.stop_event = stop_event
        self.stop_after = stop_after

    def iter_chat_full(self, system, user, **kwargs):
        with self.lock:
            self.requests.append((system, user, kwargs))
            reply = self.replies.pop(0) if self.replies is not None else self._response(system, user)
            if self.stop_after is not None and len(self.requests) >= self.stop_after:
                self.stop_event.set()
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            reply = {"text": reply}
        yield {"text": reply.get("text", ""), "done": True, "truncated": reply.get("truncated", False),
               "usage": reply.get("usage", {"available": True, "prompt_tokens": 10, "completion_tokens": 5,
                                           "completion_tokens_details": {"reasoning_tokens": 2}})}

    def _response(self, system, user):
        if system.startswith("You are an intelligent Research Relevance Evaluator."):
            docs, _ = json.JSONDecoder().raw_decode(user.split("Papers:\n", 1)[1])
            return {"text": json.dumps({"results": [rank_item(doc["id"], self.scores.get(doc["id"], self.default_score))
                                                     for doc in docs]}, ensure_ascii=False)}
        if system.startswith("你是论文速览助手"):
            return {"text": json.dumps({"tldr": "论文采用所述方法解决研究问题。", "motivation": "研究现有方法的不足。",
                                        "method": "采用文中提出的方法。", "result": "给出实验观察结果。",
                                        "conclusion": "方法在所述场景有效。"}, ensure_ascii=False)}
        return {"text": "## 一、全文翻译\n这是一份用于离线测试的精读。"}


def rank_item(paper_id, score=8.5, requirement=1):
    return {"id": paper_id, "matched_requirement_index": requirement, "score": score,
            "evidence_en": "method match", "evidence_cn": "方法相关", "tldr_en": "A useful method.",
            "tldr_cn": "论文提出相关研究方法。"}


def rank_reply(*ids):
    return json.dumps({"results": [rank_item(paper_id) for paper_id in ids]}, ensure_ascii=False)
