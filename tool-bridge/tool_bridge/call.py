"""命令行：登录Hub Server，然后通过 MCP 调用它的工具。

在项目根目录执行：
    python -m tool_bridge.call register alice       # 注册（第一个注册的用户是管理员）
    python -m tool_bridge.call login alice          # 登录，令牌保存在 ~/.agent_hub_tool_bridge_credentials.json
    python -m tool_bridge.call tools                # 列出 MCP 工具
    python -m tool_bridge.call call create_order amount=99.5
    python -m tool_bridge.call call query_order --json '{"order_id": 1}'
    python -m tool_bridge.call logout

access token 过期后会自动用 refresh token 续期。

MCP 调用本身是异步的；CLI 在子命令入口用 ``asyncio.run`` 驱动异步实现。
"""

import argparse
import asyncio
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.request
from base64 import urlsafe_b64decode
from pathlib import Path
from urllib.parse import urlsplit

from .client import McpCallError, McpClient


class CliError(Exception):
    pass


def _request(path: str, payload: dict, auth_url: str) -> dict:
    """调用Hub Server的认证接口，返回解析后的 JSON。"""
    req = urllib.request.Request(
        auth_url + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("message", e.reason)
        except (ValueError, AttributeError):
            message = e.reason
        raise CliError(f"{path} 返回 {e.code}: {message}") from None
    except urllib.error.URLError as e:
        raise CliError(f"连不上 {auth_url}，请确认Hub Server已启动（{e.reason}）") from None


# ---------- 本地保存的登录状态 ----------


def _credentials_path() -> Path:
    override = os.environ.get("TOOL_BRIDGE_CREDENTIALS")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".agent_hub_tool_bridge_credentials.json"


def _load_tokens() -> dict:
    path = _credentials_path()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_tokens(tokens: dict | None):
    path = _credentials_path()
    if tokens is None:
        path.unlink(missing_ok=True)
        return
    path.write_text(json.dumps(tokens), encoding="utf-8")
    path.chmod(0o600)


def _is_expired(token: str, leeway: int = 30) -> bool:
    """只读令牌里的过期时间，不验签（验签由Hub Server负责）。"""
    try:
        segment = token.split(".")[1]
        payload = json.loads(urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        return payload["exp"] <= time.time() + leeway
    except (IndexError, ValueError, KeyError, TypeError):
        return True


def _access_token(auth_url: str) -> str:
    saved = _load_tokens()
    if saved.get("access_token") and not _is_expired(saved["access_token"]):
        return saved["access_token"]
    if not saved.get("refresh_token"):
        raise CliError("尚未登录，请先执行: python -m tool_bridge.call login <用户名>")
    try:
        tokens = _request("/api/auth/refresh", {"refresh_token": saved["refresh_token"]}, auth_url)
    except CliError:
        _save_tokens(None)
        raise CliError(
            "登录已失效，请重新执行: python -m tool_bridge.call login <用户名>"
        ) from None
    _save_tokens(tokens)
    return tokens["access_token"]


# ---------- 子命令 ----------


def cmd_register(args):
    password = getpass.getpass("设置密码: ")
    if password != getpass.getpass("再输一次: "):
        raise CliError("两次输入的密码不一致")
    user = _request(
        "/api/auth/register", {"username": args.username, "password": password}, args.auth_url
    )
    print(f"注册成功: {user['username']}（角色 {user['role']}）")


def cmd_login(args):
    tokens = _request(
        "/api/auth/login",
        {"username": args.username, "password": getpass.getpass("密码: ")},
        args.auth_url,
    )
    _save_tokens(tokens)
    print(f"已登录: {tokens['user']['username']}（角色 {tokens['user']['role']}）")


def cmd_logout(args):
    saved = _load_tokens()
    if saved.get("refresh_token"):
        try:
            _request("/api/auth/logout", {"refresh_token": saved["refresh_token"]}, args.auth_url)
        except CliError:  # 服务端连不上也不影响本地退出
            pass
    _save_tokens(None)
    print("已退出登录")


async def cmd_tools(args) -> int:
    client = McpClient(args.server)
    try:
        for t in await client.alist_tools(_access_token(args.auth_url)):
            required = t.input_schema.get("required", [])
            params = ", ".join(
                f"{name}{'' if name in required else '?'}"
                for name in t.input_schema.get("properties", {})
            )
            print(f"{t.name}({params})  {t.description}")
    finally:
        await client.aclose()
    return 0


async def cmd_call(args) -> int:
    if args.json:
        try:
            arguments = json.loads(args.json)
        except ValueError:
            raise CliError("--json 的内容不是合法 JSON") from None
    else:
        arguments = {}
        for item in args.assignments:
            key, sep, raw = item.partition("=")
            if not sep or not key:
                raise CliError(f"参数要写成 key=value，收到: {item}")
            try:
                arguments[key] = json.loads(raw)  # 数字、布尔等按 JSON 解析，其余当字符串
            except ValueError:
                arguments[key] = raw
    client = McpClient(args.server)
    try:
        result = await client.acall_tool(args.name, arguments, _access_token(args.auth_url))
    finally:
        await client.aclose()
    if result.is_error:
        print(f"工具执行失败: {result.text}")
        return 1
    print(result.text)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tool_bridge.call", description="通过 MCP 调用Hub Server的工具"
    )
    default_server = os.environ.get("HUB_SERVER_MCP_URL", "http://127.0.0.1:8001/mcp")
    parser.add_argument("--server", default=default_server, help="Hub Server的 MCP 地址")
    parser.add_argument("--auth-url", help="Hub Server的认证接口地址，默认与 MCP 地址同源")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("register").add_argument("username")
    sub.add_parser("login").add_argument("username")
    sub.add_parser("logout")
    sub.add_parser("tools")
    call = sub.add_parser("call")
    call.add_argument("name")
    call.add_argument("assignments", nargs="*", help="工具参数，写成 key=value")
    call.add_argument("--json", help="直接给 JSON 对象作为参数")
    args = parser.parse_args(argv)

    parts = urlsplit(args.server)
    args.auth_url = args.auth_url or f"{parts.scheme}://{parts.netloc}"
    handlers = {
        "register": cmd_register,
        "login": cmd_login,
        "logout": cmd_logout,
        "tools": cmd_tools,
        "call": cmd_call,
    }
    try:
        if args.command in ("tools", "call"):
            return asyncio.run(handlers[args.command](args)) or 0
        return handlers[args.command](args) or 0
    except (CliError, McpCallError) as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
