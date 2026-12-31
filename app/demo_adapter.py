"""Local example for exercising the visitor channel. No model or network client."""
import json
import uuid

from channels import encode
from release import GPT_MODEL, DS_MODEL


def submit(ans, p="GPT"):
    identifier = "resp_" + uuid.uuid4().hex
    if p == "DS":
        return 200, encode({
            "id": identifier, "model": DS_MODEL,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": ans}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
        })
    if p != "GPT":
        raise ValueError("unknown adapter")
    return 200, encode({
        "id": identifier, "model": GPT_MODEL, "status": "completed",
        "output": [{"type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": encode(ans).decode()}]}],
        "usage": {"input_tokens": 100, "output_tokens": 12, "total_tokens": 112},
    })


def views(body):
    return [json.loads(m["content"].split("\n", 1)[1])["view"]
            for m in json.loads(body)["input"] if m["role"] == "user"]


class Offline:
    mode = "synthetic"

    def __init__(self, fn=None):
        self.fn = fn or answer

    def exchange(self, p, body, external, deadline):
        if p == "DS":
            return submit("离线工具演示，没有发送外部请求。", p)
        return submit(self.fn(views(body)), p)


def answer(frames):
    """A fixed example, used exclusively with a synthetic profile."""
    first = frames[0]
    event = first.get("event", {})
    if len(frames) == 1 and event.get("ack") == "ack_letter":
        return {"lookup": "inbox", "delivery": event["id"]}
    observation = frames[-1].get("observation", {})
    items = observation.get("result", [])
    if (observation.get("lookup") == "inbox" and len(items) == 1
            and event.get("ack") == "ack_letter" and items[0].get("id") == event["id"]
            and "payload" in items[0] and items[0].get("owner") == ""
            and items[0].get("topic") == "letter"):
        return {"mode": "wait", "actions": [
            {"op": "ack_letter", "delivery": event["id"]},
            {"op": "local_reply", "delivery": event["id"],
             "body": "已收到这封信。这是离线演示的固定回复。"},
        ]}
    return {"mode": "wait"}
