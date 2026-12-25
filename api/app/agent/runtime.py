"""Runs one Genie turn and yields UI events (token, tool_call, tool_result, cart, preview, order, done)."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import aclosing

from langchain_core.messages import AIMessageChunk, HumanMessage

from app.agent.context import build_context
from app.agent.graph import graph as default_graph
from app.agent.graph import message_text
from app.agent.resilience import ModelNotConfigured, ResilientModel, describe, is_transient
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.services.users import get_user

logger = logging.getLogger(__name__)

# Optional httpx client factory for the agent's MCP connection (used by in-process evals/tests).
mcp_httpx_client_factory = None

# The default graph keeps its state in process memory. The app's lifespan swaps in one whose checkpointer
# is the database (see checkpointing.py), so chats survive a restart.
_graph = default_graph


def use_graph(compiled=None) -> None:
    """Run Genie on `compiled`; None restores the in-memory default."""
    global _graph
    _graph = compiled or default_graph


def current_graph():
    return _graph


def thread_key(user_id: str, thread_id: str) -> str:
    return f"{user_id}:{thread_id}"


def make_llm(model: str | None = None):
    settings = get_settings()
    if not settings.llm_api_key:
        raise ModelNotConfigured("GEMINI_API_KEY is not configured on the server.")
    from langchain_google_genai import ChatGoogleGenerativeAI

    # max_retries=1: retrying belongs to ResilientModel, which waits visibly and within a budget.
    return ChatGoogleGenerativeAI(
        model=model or settings.gemini_model,
        google_api_key=settings.llm_api_key,
        temperature=0.2,
        max_retries=1,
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
    user_id: str,
    token: str,
    thread_id: str,
    message: str,
    llm=None,
    tools: list | None = None,
    resume: bool = False,
) -> AsyncIterator[dict]:
    """Stream one turn. With `resume`, a turn that failed part-way continues where it stopped."""
    started = time.perf_counter()
    genie = _graph  # fixed for the whole turn, even if the app is shutting down around it
    key = thread_key(user_id, thread_id)
    try:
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
                available = await get_tools()
                specs = [t for name, t in available.items() if name != "place_order"]
                primary = (llm or make_llm()).bind_tools(specs)
                backup = get_settings().gemini_fallback_model if llm is None else None
                bound = ResilientModel(primary, make_llm(backup).bind_tools(specs) if backup else None)
            return bound

        config = {
            "configurable": {"thread_id": key, "get_llm": get_llm, "get_tools": get_tools},
            "recursion_limit": 60,
        }
        snapshot = await genie.aget_state(config)
        before = snapshot.values or {}
        resuming = resume and bool(snapshot.next)  # nothing to resume after a completed turn
        inputs = (
            None
            if resuming
            else {"messages": [HumanMessage(message)], "context": context, "cart_spice": cart_spice}
        )
        tool_calls = 0
        async with aclosing(genie.astream(inputs, config, stream_mode=["messages", "custom"])) as events:
            async for mode, chunk in events:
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
        after = (await genie.aget_state(config)).values or {}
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
                "awaiting_cancel": bool(after.get("pending_cancel")),
            },
        }
    except Exception as exc:
        if is_transient(exc):
            logger.warning("genie turn %s failed after retries: %s", key, exc)
        else:
            logger.exception("genie turn %s failed", key)
        failure = describe(exc)
        yield {
            "event": "error",
            "data": {
                "message": failure.message,
                "code": failure.code,
                "retryable": failure.retryable,
                "retry_after": failure.retry_after,
            },
        }
