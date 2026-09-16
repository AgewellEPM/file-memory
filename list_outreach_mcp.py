"""Business-scoped access to the installed Outreach MCP adapter; no sending tools."""
import argparse
import copy
import importlib.util
import json
from pathlib import Path
import sys
import uuid

READ_TOOLS = {"business.read", "notes.list", "contacts.list", "contacts.read", "outcomes.list", "meetings.list"}
DRAFT_TOOLS = {"notes.save", "outreach.draft"}
CONNECTION_HELP = "Open Outreach, wait for its MCP connection, then choose Link Business again"


def adapter():
    path = Path.home() / "Applications/Outreach.app/Contents/Resources/outreach-mcp.py"
    if not path.is_file():
        raise ValueError("Install Outreach to connect its MCP application tools")
    spec = importlib.util.spec_from_file_location("outreach_adapter", path)
    if spec is None or spec.loader is None:
        raise ValueError("The installed Outreach MCP adapter could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tool_result(name, arguments):
    """Read an MCP text result without leaking adapter exceptions into the UI."""
    try:
        response = adapter().call({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments}})
    except (OSError, RuntimeError) as exc:
        raise ValueError(CONNECTION_HELP) from exc
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Outreach returned invalid connection data. " + CONNECTION_HELP) from exc
    if not isinstance(response, dict):
        raise ValueError("Outreach returned an invalid MCP reply")
    if "error" in response:
        error = response["error"]
        message = error.get("message") if isinstance(error, dict) else None
        raise ValueError(message if isinstance(message, str) and message else CONNECTION_HELP)
    result = response.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("content"), list):
        raise ValueError("Outreach returned an invalid tool result")
    blocks = result["content"]
    if any(not isinstance(block, dict) or
           (block.get("type") == "text" and not isinstance(block.get("text"), str))
           for block in blocks):
        raise ValueError("Outreach returned invalid tool content")
    content = "\n".join(block["text"] for block in blocks if block.get("type") == "text")
    if result.get("isError"):
        raise ValueError(content or CONNECTION_HELP)
    return content


def scoped_request(request, project_id, mode, relay):
    project_id = str(uuid.UUID(project_id))
    if mode not in {"analyze", "build"}:
        raise ValueError("Unknown application mission mode")
    request = dict(request)
    allowed = READ_TOOLS | (DRAFT_TOOLS if mode == "build" else set())
    method = request.get("method")
    if method == "tools/call":
        if not isinstance(request.get("params"), dict):
            raise ValueError("Outreach tool parameters must be an object")
        params = dict(request.get("params") or {})
        if params.get("name") not in allowed:
            raise ValueError("This application mission can only read its linked business and prepare authorized drafts")
        if "arguments" in params and not isinstance(params["arguments"], dict):
            raise ValueError("Outreach tool arguments must be an object")
        arguments = dict(params.get("arguments", {}))
        supplied = arguments.get("projectID", project_id)
        if str(supplied).lower() != project_id.lower():
            raise ValueError("Outreach business does not match the linked application")
        arguments["projectID"] = project_id
        params["arguments"] = arguments
        request["params"] = params
    elif method not in {"initialize", "ping", "tools/list", "notifications/initialized"}:
        raise ValueError("Unsupported Outreach MCP method")
    response = relay(request)
    if not isinstance(response, dict):
        raise ValueError("Outreach returned an invalid MCP reply")
    if method == "tools/list" and "result" in response:
        response = copy.deepcopy(response)
        if not isinstance(response["result"], dict):
            raise ValueError("Outreach returned an invalid tool catalog")
        catalog = response["result"].get("tools")
        if not isinstance(catalog, list) or any(not isinstance(tool, dict) for tool in catalog):
            raise ValueError("Outreach returned an invalid tool catalog")
        response["result"]["tools"] = [tool for tool in catalog if tool.get("name") in allowed]
        for tool in response["result"]["tools"]:
            schema = tool.setdefault("inputSchema", {"type": "object", "properties": {}})
            if not isinstance(schema, dict) or not isinstance(schema.get("properties", {}), dict):
                raise ValueError("Outreach returned an invalid tool schema")
            schema.setdefault("properties", {})["projectID"] = {
                "type": "string", "enum": [project_id], "default": project_id,
                "description": "The exact Outreach business linked to this application; supplied automatically if omitted.",
            }
    return response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--mode", choices=["analyze", "build"], required=True)
    args = parser.parse_args()
    project = str(uuid.UUID(args.project_id))
    bridge = None
    for line in sys.stdin:
        request = {}
        try:
            if len(line) > 900_000:
                raise ValueError("Request too large")
            request = json.loads(line)
            if not isinstance(request, dict):
                request = {}
                raise ValueError("Expected a JSON-RPC object")
            if "id" not in request:
                continue
            if bridge is None:
                bridge = adapter()
            result = scoped_request(request, project, args.mode, bridge.call)
        except Exception as exc:
            result = {"jsonrpc": "2.0", "id": request.get("id"), "error": {"code": -32603, "message": str(exc)}}
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
