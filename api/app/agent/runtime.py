"""Runs one Genie turn and yields UI events (token, tool_call, tool_result, cart, preview, order, done)."""

import asyncio
import time
from collections import defaultdict
from collections.abc import AsyncIterator

from langchain_core.messages import AIMessageChunk, HumanMessage

from app.agent.context import build_context
from app.agent.graph import graph, message_text
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.services.users import get_user

_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

# Optional httpx client factory for the agent's MCP connection (used by in-process evals/tests).
mcp_httpx_client_factory = None


def make_llm():
    settings = get_settings()
    if not settings.llm_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured on the server.")
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=settings.gemini_model, google_api_key=settings.llm_api_key, temperature=0.2, max_retries=3
    )


async def load_mcp_tools(token: str) -> list:
    from langchain_mcp_adapters.client import MultiServerMCPClient

    conn = {
        "transport": "streamable_http",
        "url": get_settings().resolved_mcp_url,
        "headers": {"Authorization": f"Bearer {token}"},
    }
    if mcp_httpx_client_factory is not None:
        conn["httpx_client_factory"] = mcp_httpx_client_factory
    client = MultiServerMCPClient({"twiggy": conn})
    return await client.get_tools()


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    s = get_settings()
    return round(input_tokens / 1e6 * s.price_input_per_m + output_tokens / 1e6 * s.price_output_per_m, 6)


async def run_turn(
    user_id: str, token: str, thread_id: str, message: str, llm=None, tools: list | None = None
) -> AsyncIterator[dict]:
    started = time.perf_counter()
    key = f"{user_id}:{thread_id}"  # threads are namespaced per user, so nobody can read another user's chat
    async with _locks[key]:
        async with SessionLocal() as session:
            user = await get_user(session, user_id)
            context, cart_spice = await build_context(session, user_id, user.profile)
        # Resolve per-user tools and the model only on the graph paths that use them.
        registry = None
        bound = None

        async def get_tools():
            nonlocal registry
            if registry is None:
                available = tools if tools is not None else await load_mcp_tools(token)
                registry = {tool.name: tool for tool in available}
            return registry

        async def get_llm():
            nonlocal bound
            if bound is None:
                model = llm or make_llm()
                available = await get_tools()
                bound = model.bind_tools([t for name, t in available.items() if name != "place_order"])
            return bound

        config = {
            "configurable": {"thread_id": key, "get_llm": get_llm, "get_tools": get_tools},
            "recursion_limit": 60,
        }
        before = (await graph.aget_state(config)).values or {}
        tool_calls = 0
        try:
            async for mode, chunk in graph.astream(
                {"messages": [HumanMessage(message)], "context": context, "cart_spice": cart_spice},
                config,
                stream_mode=["messages", "custom"],
            ):
                if mode == "messages":
                    msg, meta = chunk
                    if meta.get("langgraph_node") == "agent" and isinstance(msg, AIMessageChunk):
                        text = message_text(msg.content)
                        if text:
                            yield {"event": "token", "data": {"text": text}}
                elif mode == "custom":
                    if chunk["event"] == "tool_call":
                        tool_calls += 1
                    yield chunk
        except Exception as exc:
            yield {"event": "error", "data": {"message": f"Genie failed: {exc}"}}
            return
        after = (await graph.aget_state(config)).values or {}
        final = ""
        if after.get("messages"):
            final = message_text(after["messages"][-1].content)
        in_tok = after.get("input_tokens", 0) - before.get("input_tokens", 0)
        out_tok = after.get("output_tokens", 0) - before.get("output_tokens", 0)
        yield {
            "event": "done",
            "data": {
                "text": final,
                "tool_calls": tool_calls,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cost_usd": cost_usd(in_tok, out_tok),
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "awaiting_confirmation": bool(after.get("pending")),
                "awaiting_amount": bool((after.get("pending") or {}).get("awaiting_amount")),
            },
        }
