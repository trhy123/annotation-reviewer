# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=1.20,<2", "PySide6-Essentials>=6.7,<7"]
# ///
"""Local Python client and stdio MCP adapter for a running Annotation Reviewer."""
import asyncio
import json
import os
from pathlib import Path
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalSocket


def _profile():
    path = os.environ.get('AR_REVIEWER_DISCOVERY')
    if not path:
        return None
    try:
        profile = json.loads(Path(path).read_text(encoding='utf8'))
        # Discovery appends a session epoch to the three GUI revision counters.
        # Publish that same wire format to validating MCP clients.
        for tool in profile['tools']:
            revision = tool['inputSchema']['properties'].get('revision')
            if revision is not None:
                revision.update(minItems=4, maxItems=4)
        return profile
    except (OSError, ValueError) as exc:
        raise ConnectionError('Reviewer profile unavailable. Copy Codex TOML again in MCP Details.') from exc


def request(operation, *, session=None, **arguments):
    """Send one operation from a separate process. The PNG or JPEG in image is base64."""
    profile = None if session else _profile()
    if profile is not None:
        session = profile['session']
        if not session:
            raise ConnectionError('Open Reviewer and enable MCP in Display → Others.')
    else:
        session = session or os.environ.get('AR_REVIEWER_SESSION')
    if not session:
        raise RuntimeError('Start a session in Display → Others → MCP and use its current configuration.')
    endpoint, _, token = session.partition('.')
    if not token or not endpoint.startswith('ar-') or not endpoint[3:].isalnum():
        raise ValueError('Invalid session. Copy the configuration from Display → Others → MCP.')
    if profile is not None:
        # The GUI revision counters can repeat after restart. Bind the revision to
        # this random pipe name without exposing any part of the secret token.
        epoch = int(endpoint[3:15], 16)
        if 'revision' in arguments:
            revision = arguments['revision']
            if not isinstance(revision, list) or not revision or revision[-1] != epoch:
                raise ValueError('Reviewer session changed. Read state before editing.')
            arguments['revision'] = revision[:-1]
    app = QCoreApplication.instance() or QCoreApplication([])
    sock = QLocalSocket()
    try:
        sock.connectToServer(endpoint)
        if not sock.waitForConnected(3000):
            raise ConnectionError('Reviewer session unavailable. Check Display → Others → MCP.')
        message = json.dumps(dict(token=token, operation=operation, arguments=arguments), allow_nan=False).encode() + b'\n'
        if len(message) > 1024 * 1024:
            raise ValueError('Request exceeds 1 MiB.')
        sock.write(message)
        deadline = time.monotonic() + 30
        data = bytearray()
        while not data.endswith(b'\n'):
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0 or (not sock.bytesAvailable() and not sock.waitForReadyRead(remaining)):
                raise ConnectionError('No complete reply. Check Reviewer state before retrying.')
            data.extend(sock.readAll().data())
        # Wait for the GUI to retire this pipe before a rapid follow-up request.
        # Never retry a mutation when delivery is uncertain.
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.waitForDisconnected(3000)
        response = json.loads(data)
        if 'error' in response:
            raise RuntimeError(response['error'])
        result = response['result']
        if profile is not None and isinstance(result, dict) and isinstance(result.get('revision'), list):
            result['revision'].append(epoch)
        return result
    finally:
        sock.abort()


async def main():
    from mcp import types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    server = Server('annotation-reviewer')

    @server.list_tools()
    async def list_tools():
        # Some hosts cache the catalogue at startup. The GUI authorizes every call.
        profile = _profile()
        rows = profile['tools'] if profile is not None else request('tools')
        return [types.Tool(**row) for row in rows]

    @server.call_tool()
    async def call_tool(name, arguments):
        result = request(name, **arguments)
        content = []
        if name == 'image':
            key = arguments.get('format', 'png')
            content.append(types.ImageContent(type='image', data=result.pop(key), mimeType='image/' + key))
        content.append(types.TextContent(type='text', text=json.dumps(result, ensure_ascii=False)))
        return content

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == '__main__':
    asyncio.run(main())
