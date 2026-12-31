"""One explicit, isolated model-list GET. No prompts, response bodies or keys are logged."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_settings
from api_transport import connect, endpoint

LIMIT = 2 * 1024 * 1024
ERRORS = {
    "input": "无法验证当前配置，请检查地址和密钥后重试。",
    "network": "无法连接，请检查网络、HTTPS 证书和服务地址。",
    "redirect": "服务返回了重定向，已停止。请直接填写受信任的最终地址。",
    "auth": "服务未接受该密钥，或密钥没有列出模型的权限。",
    "unavailable": "服务没有提供模型列表接口。请核对基础路径，也可以手动填写模型名。",
    "rate": "当前请求受到频率限制，请稍后手动测试。",
    "http": "服务返回错误，请检查服务状态和基础路径。",
    "format": "服务已响应，但模型列表格式不兼容。仍可手动填写模型名。",
}


def inspect_models(raw, key):
    def unique(pairs):
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise ValueError()
        return mapping
    try:
        obj = json.loads(raw, object_pairs_hook=unique)
        rows = obj["data"]
        if not isinstance(rows, list) or len(rows) > 10000 or obj.get("error"):
            return {"error": "format"}
        models = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            name = row["id"]
            if key and key in name:
                continue
            try:
                name = api_settings.validate_model(name)
            except ValueError:
                continue
            models.add(name)
        if rows and not models:
            return {"error": "format"}
        return {"models": sorted(models)}
    except (TypeError, KeyError, ValueError, UnicodeError, RecursionError):
        return {"error": "format"}


def run(data):
    try:
        p = data["provider"]
        base = api_settings.normalize_base(data["base"])
        host, port, path = endpoint(p, base, models=True)
        key = api_settings.resolve_key(p, base=base, revision=data["revision"],
                                       key=data["key"], clear=data["clear"])
        if not key:
            return {"error": "input"}
    except Exception:
        return {"error": "input"}
    try:
        client = connect(host, port, 7)
        try:
            client.request("GET", path, headers={
                "Authorization": "Bearer " + key, "Connection": "close",
                "Accept": "application/json", "Accept-Encoding": "identity",
            })
            response = client.getresponse()
            status = response.status
            if 300 <= status < 400:
                return {"error": "redirect"}
            if status != 200:
                return {"error": {401: "auth", 403: "auth", 404: "unavailable",
                                  405: "unavailable", 429: "rate"}.get(status, "http")}
            data = response.read(LIMIT + 1)
            if len(data) > LIMIT or response.length not in (0, None):
                return {"error": "format"}
            return inspect_models(data, key)
        finally:
            client.close()
    except Exception:
        return {"error": "network"}


if __name__ == "__main__":
    try:
        if not __debug__ or sys.argv[1:] != ["--list"]:
            raise ValueError()
        packet = sys.stdin.buffer.read(32769)
        if len(packet) > 32768:
            raise ValueError()
        result = run(json.loads(packet))
    except Exception:
        result = {"error": "input"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
