"""Deployment smoke test. Never echo credentials or raw responses."""
import datetime as dt
import json
import os
import re
import secrets
import sys
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def check(url, user, key):
    parsed = urlsplit(url)
    if not key or not re.fullmatch(r"[\w.-]+", user) or user in (".", ".."):
        raise ValueError("configuration")
    if not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("URL")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("HTTPS required")
    client = build_opener(NoRedirect())

    def call(path, data=None, method=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(url.rstrip("/") + path, data=body, method=method)
        if path != "/health":
            req.add_header("Authorization", "Bearer " + key)
            req.add_header("Content-Type", "application/json")
        with client.open(req, timeout=30) as response:
            result = json.load(response)
        if path == "/health":
            if result.get("healthy") is not True:
                raise ValueError("health")
        elif result.get("status") != "ok":
            raise ValueError("status")
        return result.get("result")

    print("1/4 检查服务健康")
    call("/health")
    print("2/4 检查检索接口")
    call("/api/v1/search/find", {"query": "部署验收", "limit": 3})
    print("3/4 写入并核对临时记录")
    now = dt.datetime.now()
    marker = secrets.token_hex(12)
    uri = f"viking://user/{user}/memories/events/{now:%Y/%m/%d}/deploy-verify-{marker}.md"
    content = (f"project: general\nwriter: verify.sh\ndevice: test\nas-of: {now.isoformat()}\n"
               f"domain: test\n\n# 部署验收测试 {marker}")
    query = "?" + urlencode({"uri": uri})
    try:
        call("/api/v1/content/write", {"uri": uri, "content": content, "mode": "create"})
    except Exception:
        print("未确认写入，请核查临时路径", uri, file=sys.stderr)
        raise
    try:
        result = call("/api/v1/content/read" + query)
        if isinstance(result, dict):
            result = result.get("content")
        if not isinstance(result, str) or result.strip() != content:
            raise ValueError("readback")
    finally:
        print("4/4 清理临时记录")
        try:
            call("/api/v1/fs" + query, method="DELETE")
        except Exception:
            print("清理未确认，请手动核查", uri, file=sys.stderr)
            raise


if __name__ == "__main__":
    try:
        check(os.getenv("OV_URL", "http://127.0.0.1:1933"),
              os.getenv("OV_USER", "default"), os.getenv("OV_KEY", ""))
    except Exception as error:
        sys.exit(f"验收失败（{type(error).__name__}），请检查当前步骤、OV_URL、OV_USER 与 OV_KEY")
    print("四项验收通过")
