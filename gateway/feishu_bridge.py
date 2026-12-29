"""Restricted client for the local Feishu MCP service."""
import json
import re
from datetime import timedelta

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import CallToolResult, TextContent
from policy import PRIVATE

URL = 'http://127.0.0.1:1934/mcp'
OFFLINE = '飞书通道暂不可用，请稍后'
FEISHU_PRIVATE = re.compile(
    '|'.join(term for term in PRIVATE.pattern.split('|')
             if term not in {'secret', 'token', 'credential', 'password'}),
    PRIVATE.flags,
)
HIGHLIGHT_TAG = re.compile(r'</?h\b[^>]*>', re.I)
REQUEST_TEXT_FIELDS = ('query', 'title', 'keyword', 'doc')
TITLE_FIELDS = {'title', 'title_highlighted', 'name', 'doc_title', 'table_name', 'base_name', 'app_name'}
NON_TITLE_BRANCHES = {'content', 'body', 'markdown', 'blocks', 'text', 'icon_info', 'metadata', 'meta'}
READ_ACTIONS = frozenset({
    'url_resolve', 'title_resolve', 'base_get', 'table_list', 'field_list',
    'view_list', 'record_list', 'record_get', 'record_search', 'data_query',
})
UPSTREAM = {
    'feishu_fetch': ('feishu_docs_fetch', 120),
    'feishu_search': ('feishu_drive_search', 120),
    'feishu_inspect': ('feishu_drive_inspect', 120),
    'feishu_base_query': ('feishu_base_query', 120),
    'feishu_import': ('feishu_drive_import', 900),
    'feishu_create_doc': ('feishu_docs_create', 120),
    'feishu_update_doc': ('feishu_docs_update', 180),
}


def direct_client(**kwargs):
    return httpx.AsyncClient(trust_env=False, follow_redirects=False, **kwargs)


def private_feishu_title(value):
    if isinstance(value, dict):
        for field, item in value.items():
            if field in TITLE_FIELDS and isinstance(item, str):
                if FEISHU_PRIVATE.search(HIGHLIGHT_TAG.sub('', item)):
                    return True
            elif field not in NON_TITLE_BRANCHES and private_feishu_title(item):
                return True
    if isinstance(value, list):
        return any(private_feishu_title(item) for item in value)
    return False


def filter_feishu_payload(tool, payload):
    data = payload.get('data') if isinstance(payload, dict) else None
    results = data.get('results') if isinstance(data, dict) else None
    if tool == 'feishu_search' and isinstance(results, list):
        visible = [row for row in results if not private_feishu_title(row)]
        return {**payload, 'data': {**data, 'results': visible, 'filtered': len(results) - len(visible)}}
    if private_feishu_title(payload):
        raise ValueError('飞书返回含私域内容')
    return payload


def filter_feishu_result(tool, result):
    structured = filter_feishu_payload(tool, result.structuredContent)
    content = []
    for block in result.content:
        if isinstance(block, TextContent):
            try:
                value = json.loads(block.text)
            except ValueError:
                content.append(block)
                continue
            filtered = filter_feishu_payload(tool, value)
            if filtered is not value:
                block = block.model_copy(update={'text': json.dumps(filtered, ensure_ascii=False)})
        content.append(block)
    return result.model_copy(update={'structuredContent': structured, 'content': content})


async def call_feishu(home, tool, **arguments):
    name, seconds = UPSTREAM[tool]
    arguments = {key: value for key, value in arguments.items() if value is not None}
    read_only = tool not in {'feishu_import', 'feishu_create_doc', 'feishu_update_doc'}
    if read_only and any(FEISHU_PRIVATE.search(arguments.get(field, '')) for field in REQUEST_TEXT_FIELDS):
        raise ValueError('飞书请求含私域内容')
    try:
        key = (home / '.local/share/feishu-mcp/api_key').read_text(encoding='utf8').strip()
        if not key:
            raise ValueError('Empty channel key')
        async with streamablehttp_client(
            URL, headers={'X-API-Key': key}, timeout=5, sse_read_timeout=seconds + 10,
            httpx_client_factory=direct_client,
        ) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=5)) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments, read_timeout_seconds=timedelta(seconds=seconds + 5))
    except Exception:
        # Transport failures can arrive as exception groups. Keep headers and
        # upstream diagnostics out of cloud responses and logs.
        return CallToolResult(isError=True, content=[TextContent(type='text', text=OFFLINE)])
    return filter_feishu_result(tool, result) if read_only else result
