"""Genie: a LangGraph agent over the Twiggy MCP tools, with code-level gates around ordering.

Only the checkout branch can place an order. The model can search, edit and preview.
"""

import json
import operator
from typing import Annotated, Any, TypedDict
from uuid import uuid4

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from app.agent.policy import (
    OrderLimits,
    apply_limits,
    confirmation_amount,
    confirms_cancellation,
    is_affirmative,
    message_limits,
    opening_question,
    requested_quantity,
)
from app.agent.prompts import SYSTEM_PROMPT
from app.core.config import get_settings
from app.core.errors import DomainError

CART_TOOLS = {"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart"}
MAX_TOOL_TEXT = 12000


class GenieState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    context: str
    cart_spice: dict[str, int]
    pending: dict | None
    order_block: str | None
    cart_edit_failed: bool
    limits: OrderLimits
    steps: int
    tool_calls: Annotated[int, operator.add]
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    notice: str | None


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "".join(parts)
    return str(content)


def _error_text(exc: Exception) -> str:
    arg = exc.args[0] if exc.args else exc
    if isinstance(arg, list):
        return " ".join(message_text([b]) for b in arg) or str(exc)
    return str(arg)


def _emit(event: str, data: dict) -> None:
    try:
        get_stream_writer()({"event": event, "data": data})
    except Exception:  # not streaming (e.g. unit tests calling ainvoke)
        pass


def _last_human(state: GenieState) -> str:
    for m in reversed(state.get("messages", [])):
        if isinstance(m, HumanMessage):
            return message_text(m.content)
    return ""


async def prepare(state: GenieState) -> dict:
    text = _last_human(state)
    pending = state.get("pending")
    if not is_affirmative(text) and confirmation_amount(text) is None:
        pending = None  # an intervening question, refusal or edit needs a new preview
    return {
        "pending": pending,
        "limits": message_limits(state.get("limits", {}), text, state["cart_spice"]),
        "steps": 0,
        "notice": None,
        "order_block": None,
        "cart_edit_failed": False,
    }


async def checkout(state: GenieState, config) -> dict:
    pending = state["pending"]
    assert pending is not None
    total = pending["total"]
    amount = confirmation_amount(_last_human(state))
    args = {"confirmation_id": pending["confirmation_id"]}
    if pending["requires_ack"]:
        if not pending.get("awaiting_amount") or amount != total:
            return {
                "pending": {**pending, "awaiting_amount": True},
                "messages": [AIMessage(f"Please re-confirm the amount. Reply “confirm ₹{total}” to order.")],
            }
        args["acknowledge_total"] = total
    elif amount is not None and amount != total:
        return {"messages": [AIMessage(f"That doesn't match the preview of ₹{total}. No order placed.")]}

    call = {"id": "checkout", "name": "place_order", "args": args}
    _emit("tool_call", {**call, "args": {"total": total}})
    tools = await config["configurable"]["get_tools"]()
    tool = tools["place_order"]
    text, order, ok = await _invoke_tool(tool, call)
    if ok and order and order.get("order_id"):
        _emit("order", order)
        reply = f"Order {order['order_id']} placed for ₹{total}. ETA: {order['eta_minutes']} minutes."
    else:
        ok = False
        reply = f"Checkout wasn't confirmed. Check your orders before retrying. {text[:300]}"
    _emit("tool_result", {"id": call["id"], "name": call["name"], "ok": ok, "summary": reply})
    return {
        "messages": [AIMessage(reply)],
        "pending": None,
        "tool_calls": 1,
        "limits": {} if ok else state.get("limits", {}),
    }


def _reply(text: str) -> dict:
    _emit("token", {"text": text})
    return {"messages": [AIMessage(text)]}


def _quantity_edit(state: GenieState, qty: int) -> dict:
    items = state["cart_spice"]
    if not items:
        return _reply("Your cart is empty. Which dish should I add?")
    if len(items) != 1:
        return _reply("Which dish in your cart should I change?")
    if not 1 <= qty <= get_settings().max_qty_per_item:
        return _reply(f"How many portions would you like, from 1 to {get_settings().max_qty_per_item}?")
    if state["steps"] == 0:
        calls = [
            {
                "name": "update_cart_item",
                "args": {"dish_id": next(iter(items)), "qty": qty},
                "id": uuid4().hex,
            },
            {"name": "preview_order", "args": {}, "id": uuid4().hex},
        ]
        return {"messages": [AIMessage("", tool_calls=calls)], "steps": 1}

    if state.get("pending"):
        notice = state.get("notice") or "Shall I place this order?"
        return _reply(f"Quantity set to {qty}. Review the updated preview. {notice}")
    for result in state["messages"][-2:]:
        if isinstance(result, ToolMessage) and result.status == "error":
            return _reply(f"No order placed. {message_text(result.content)[:300]}")
    return _reply("I couldn't verify the updated preview. Please review the cart before continuing.")


async def agent(state: GenieState, config) -> dict:
    text = _last_human(state)
    qty = requested_quantity(text)
    if qty is not None:
        return _quantity_edit(state, qty)
    if len(state["messages"]) == 1:
        question = opening_question(text)
        if question:
            return _reply(question)
    llm = await config["configurable"]["get_llm"]()
    settings = get_settings()
    context = state.get("context", "")
    if state.get("limits"):
        context += f"\n- Current order restrictions: {json.dumps(state['limits'])}"
    system = SystemMessage(SYSTEM_PROMPT.format(context=context))
    steps = state.get("steps", 0) + 1
    if steps > settings.agent_max_steps:
        return {
            "messages": [AIMessage("Sorry, I couldn't finish that. Could you rephrase or narrow it down?")],
            "steps": steps,
        }
    response: AIMessage = await llm.ainvoke([system, *state["messages"]])
    usage = getattr(response, "usage_metadata", None) or {}
    update: dict = {
        "steps": steps,
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)),
    }
    if not response.tool_calls and state.get("notice"):
        notice = state["notice"]
        response = AIMessage(content=f"{message_text(response.content).rstrip()}\n\n{notice}", id=response.id)
        _emit("token", {"text": f"\n\n{notice}"})
        update["notice"] = None
    update["messages"] = [response]
    return update


def _route_after_agent(state: GenieState) -> str:
    last = state["messages"][-1]
    if (
        isinstance(last, AIMessage)
        and last.tool_calls
        and state.get("steps", 0) <= get_settings().agent_max_steps
    ):
        return "tools"
    return END


async def _invoke_tool(tool, call: dict) -> tuple[str, dict | None, bool]:
    try:
        msg = await tool.ainvoke(
            {"type": "tool_call", "id": call["id"], "name": call["name"], "args": call["args"]}
        )
    except Exception as exc:  # MCP tool errors arrive as exceptions
        return f"ERROR: {_error_text(exc)}", None, False
    if isinstance(msg, ToolMessage):
        if msg.status == "error":
            return message_text(msg.content), None, False
        artifact = msg.artifact or {}
        structured = artifact.get("structured_content") if isinstance(artifact, dict) else None
        text = message_text(msg.content)
    else:
        structured, text = None, message_text(msg)
    if structured is None:
        try:
            structured = json.loads(text)
        except (TypeError, ValueError):
            structured = None
    return text, structured, True


async def tools_node(state: GenieState, config) -> dict:
    tools: dict = await config["configurable"]["get_tools"]()
    last: AIMessage = state["messages"][-1]
    pending = state.get("pending")
    order_block = state["order_block"]
    cart_edit_failed = state["cart_edit_failed"]
    limits = state.get("limits", {})
    notice = state.get("notice")
    out_messages: list[ToolMessage] = []

    for call in last.tool_calls:
        name, args = call["name"], dict(call.get("args") or {})
        blocked = None
        previous_limits = limits
        try:
            limits = apply_limits(limits, name, args)
        except DomainError as exc:
            blocked = f"{exc.code}: {exc.message}"
            order_block = "Ask the user to clarify their restrictions before making any changes."
        changes_order = name in CART_TOOLS or name == "preview_order"
        if limits != previous_limits or blocked or changes_order:
            pending, notice = None, None
        _emit("tool_call", {"id": call["id"], "name": name, "args": args})

        if name == "place_order":
            blocked = "BLOCKED_BY_GENIE: only the user can confirm a preview. Ask and stop."
        elif order_block and changes_order and not blocked:
            blocked = f"BLOCKED_BY_GENIE: {order_block}"
        elif name == "preview_order" and cart_edit_failed and not blocked:
            blocked = "BLOCKED_BY_GENIE: the cart edit failed. Correct it before previewing."
        elif name == "cancel_order" and not confirms_cancellation(
            _last_human(state), str(args.get("order_id", ""))
        ):
            blocked = "BLOCKED_BY_GENIE: ask the user to reply 'cancel ORD-…' with the exact order id."

        tool = tools.get(name)
        if blocked:
            text, structured, ok = blocked, None, False
        elif tool is None:
            text, structured, ok = f"ERROR: unknown tool '{name}'", None, False
        else:
            text, structured, ok = await _invoke_tool(tool, {**call, "args": args})

        if name in CART_TOOLS:
            cart_edit_failed = not ok
            if ok and structured and "cart" in structured:
                _emit("cart", structured["cart"])
        elif ok and name in {"search_dishes", "search_restaurants"} and structured:
            if structured["partial_match"] or structured["count"] == 0:
                order_block = "No exact match. Ask the user to choose an alternative and stop."
                pending, notice = None, None
        elif ok and name == "preview_order" and structured:
            pending = {
                "confirmation_id": structured["confirmation_id"],
                "total": structured["total"],
                "requires_ack": structured.get("requires_explicit_ack", False),
            }
            _emit("preview", structured)
            if pending["requires_ack"]:
                notice = (
                    f"For ₹{pending['total']}, reply yes to review, then re-confirm the amount separately."
                )
        elif ok and name == "view_cart" and structured:
            _emit("cart", structured)

        _emit("tool_result", {"id": call["id"], "name": name, "ok": ok, "summary": text[:600]})
        out_messages.append(
            ToolMessage(
                content=text[:MAX_TOOL_TEXT],
                tool_call_id=call["id"],
                name=name,
                status="success" if ok else "error",
            )
        )

    return {
        "messages": out_messages,
        "pending": pending,
        "order_block": order_block,
        "cart_edit_failed": cart_edit_failed,
        "limits": limits,
        "tool_calls": len(last.tool_calls),
        "notice": notice,
    }


def build_graph(checkpointer=None):
    g = StateGraph(GenieState)
    g.add_node("prepare", prepare)
    g.add_node("checkout", checkout)
    g.add_node("agent", agent)
    g.add_node("tools", tools_node)
    g.add_edge(START, "prepare")
    g.add_conditional_edges("prepare", lambda state: "checkout" if state.get("pending") else "agent")
    g.add_edge("checkout", END)
    g.add_conditional_edges("agent", _route_after_agent, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile(checkpointer=checkpointer or MemorySaver())


graph = build_graph()
