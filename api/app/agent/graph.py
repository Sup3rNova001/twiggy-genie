"""Genie: a LangGraph agent over the Twiggy MCP tools, with code-level gates around ordering.

Only the checkout branch can place an order. The model can search, edit and preview.
"""

import json
import operator
from typing import Annotated, Any, TypedDict
from uuid import uuid4

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from app.agent.events import emit as _emit
from app.agent.policy import (
    ORDER_ID,
    OrderLimits,
    apply_limits,
    asks_to_place,
    confirmation_amount,
    confirms_cancellation,
    confirms_pending_cancel,
    is_affirmative,
    is_question,
    is_vague_request,
    message_limits,
    opening_question,
    requested_quantity,
    ungrounded_amounts,
    vague_question,
)
from app.agent.prompts import SYSTEM_PROMPT
from app.core.config import get_settings
from app.core.errors import DomainError

CART_TOOLS = {"add_to_cart", "update_cart_item", "remove_from_cart", "clear_cart"}
GROUP_EDITS = {"create_group_order", "add_to_group_order", "remove_from_group_order", "close_group_order"}
PREVIEW_TOOLS = {"preview_order", "preview_group_order"}
MAX_TOOL_TEXT = 12000
NOTHING_TO_CONFIRM = "Nothing is waiting for your confirmation right now. What would you like to order?"
NO_PREVIEW_REPLY = (
    "I don't have an order preview to confirm yet, so nothing has been ordered. "
    "Tell me what to add or change and I'll show your cart for approval first."
)
NO_DATA_REPLY = (
    "I can't quote prices without checking the live menu. "
    "Tell me a dish, cuisine or restaurant and I'll look it up."
)


class GenieState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    context: str
    cart_spice: dict[str, int]
    pending: dict | None
    pending_cancel: dict | None
    preview_forced: bool
    order_block: str | None
    cart_edit_failed: bool
    limits: OrderLimits
    steps: int
    tool_calls: Annotated[int, operator.add]
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]
    notice: str | None
    closed_notice: str | None
    active_group: str | None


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


def _last_human(state: GenieState) -> str:
    for m in reversed(state.get("messages", [])):
        if isinstance(m, HumanMessage):
            return message_text(m.content)
    return ""


def _previous_ai_text(state: GenieState) -> str:
    """The last thing Genie said to the user before their latest message."""
    seen_latest_human = False
    for m in reversed(state.get("messages", [])):
        if not seen_latest_human:
            seen_latest_human = isinstance(m, HumanMessage)
        elif isinstance(m, AIMessage) and (text := message_text(m.content).strip()):
            return text
    return ""


def _tail(state: GenieState, reply: str = "") -> str:
    """Text owned by code that must reach the user whatever the model wrote."""
    parts = [state.get("notice")]
    closed = state.get("closed_notice")
    if closed and "clos" not in reply.lower():  # skip it when the model already said so
        parts.append(closed)
    if cancel := state.get("pending_cancel"):
        parts.append(cancel["question"])
    return "\n\n".join(p for p in parts if p)


async def prepare(state: GenieState) -> dict:
    text = _last_human(state)
    pending = state.get("pending")
    if not is_affirmative(text) and confirmation_amount(text) is None:
        pending = None  # an intervening question, refusal or edit needs a new preview
    pending_cancel = state.get("pending_cancel")
    if not confirms_pending_cancel(text):
        pending_cancel = None
    return {
        "pending": pending,
        "pending_cancel": pending_cancel,
        "preview_forced": False,
        "limits": message_limits(state.get("limits", {}), text, state["cart_spice"]),
        "steps": 0,
        "notice": None,
        "closed_notice": None,
        "order_block": None,
        "cart_edit_failed": False,
    }


def _after_prepare(state: GenieState) -> str:
    if state.get("pending"):
        return "checkout"
    return "cancel" if state.get("pending_cancel") else "agent"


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

    call = {"id": uuid4().hex, "name": "place_order", "args": args}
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
    if not ok and any(code in text for code in ("CONFIRMATION_EXPIRED:", "CART_CHANGED:")):
        name = pending.get("tool", "preview_order")
        if preview_tool := tools.get(name):
            refresh = {"id": uuid4().hex, "name": name, "args": pending.get("args", {})}
            _emit("tool_call", refresh)
            detail, preview, refreshed = await _invoke_tool(preview_tool, refresh)
            _emit(
                "tool_result", {"id": refresh["id"], "name": name, "ok": refreshed, "summary": detail[:600]}
            )
            if refreshed and preview and preview.get("confirmation_id"):
                return {
                    "messages": [
                        AIMessage(
                            "This preview changed or expired. Review the new preview and confirm again."
                        )
                    ],
                    "pending": _show_preview(name, refresh["args"], preview),
                    "tool_calls": 2,
                }
            reply = f"No order placed. I couldn't refresh the preview. {detail[:300]}"
    return {
        "messages": [AIMessage(reply)],
        "pending": None,
        "tool_calls": 1,
        "limits": {} if ok else state.get("limits", {}),
        "active_group": None
        if ok and pending.get("tool") == "preview_group_order"
        else state.get("active_group"),
    }


async def cancel(state: GenieState, config) -> dict:
    """Runs the cancellation the user just said yes to, for exactly the order Genie asked about."""
    pending = state["pending_cancel"]
    assert pending is not None
    call = {"id": "cancel", "name": "cancel_order", "args": {"order_id": pending["order_id"]}}
    _emit("tool_call", call)
    tools = await config["configurable"]["get_tools"]()
    text, order, ok = await _invoke_tool(tools["cancel_order"], call)
    if ok and order and order.get("status") == "CANCELLED":
        reply = f"Order {pending['order_id']} is cancelled."
    else:
        ok = False
        reply = f"I couldn't cancel {pending['order_id']}. {text[:300]}"
    _emit("tool_result", {"id": call["id"], "name": call["name"], "ok": ok, "summary": reply})
    return {"messages": [AIMessage(reply)], "pending_cancel": None, "tool_calls": 1}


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


def _has_tool_results(state: GenieState) -> bool:
    return any(isinstance(m, ToolMessage) for m in state["messages"])


def _model_history(messages: list[AnyMessage]) -> list[AnyMessage]:
    starts = [index for index, message in enumerate(messages) if isinstance(message, HumanMessage)]
    start = starts[-8] if len(starts) >= 8 else 0
    compact_before = starts[-2] if len(starts) > 1 else 0
    history: list[AnyMessage] = []
    responses: dict[str, ToolMessage] | None = None
    calls: list[dict] = []

    def flush() -> None:
        if responses is not None:
            history.extend(
                responses.get(call["id"])
                or ToolMessage(
                    content="This tool call was interrupted; check current state before trying again.",
                    name=call["name"],
                    tool_call_id=call["id"],
                    status="error",
                )
                for call in calls
            )

    for index in range(start, len(messages)):
        message = messages[index]
        if isinstance(message, ToolMessage):
            if responses is not None:
                text = message_text(message.content)
                responses[message.tool_call_id] = (
                    message.model_copy(update={"content": text[:600] + " ...", "artifact": None})
                    if index < compact_before and len(text) > 600
                    else message
                )
            continue
        flush()
        calls = message.tool_calls if isinstance(message, AIMessage) else []
        responses = {} if calls else None
        history.append(message)
    flush()
    return history


def _grounding(state: GenieState, system: SystemMessage) -> list[str]:
    """Everything the model was legitimately told, so a quoted price can be traced to a source."""
    texts = [message_text(system.content)]
    texts += [message_text(m.content) for m in state["messages"] if isinstance(m, HumanMessage | ToolMessage)]
    return texts


def _finish(
    state: GenieState,
    update: dict,
    reply: str,
    *,
    replaced: bool,
    message: AIMessage | None = None,
    streamed: bool = True,
) -> dict:
    """Close a turn's final reply with the code-owned questions; `replaced` discards the streamed text."""
    tail = _tail(state, reply)
    text = f"{reply.rstrip()}\n\n{tail}" if tail else reply
    if replaced:
        _emit("replace", {"text": text})
    elif tail and streamed:
        _emit("token", {"text": f"\n\n{tail}"})
    if message is not None and text == message_text(message.content):
        update["messages"] = [message]
    else:
        update["messages"] = [AIMessage(content=text, id=getattr(message, "id", None))]
    if state.get("notice"):
        update["notice"] = None
    if state.get("closed_notice"):
        update["closed_notice"] = None
    return update


async def agent(state: GenieState, config) -> dict:
    text = _last_human(state)
    qty = requested_quantity(text)
    if qty is not None and not state.get("active_group"):
        return _quantity_edit(state, qty)
    if len(state["messages"]) == 1:
        question = opening_question(text)
        if question:
            return _reply(question)
    if (
        is_affirmative(text)
        and state.get("steps", 0) == 0
        and not state.get("pending")
        and not is_question(_previous_ai_text(state))
    ):
        return _reply(NOTHING_TO_CONFIRM)  # a bare yes with nothing to confirm never reaches the model
    llm = await config["configurable"]["get_llm"]()
    settings = get_settings()
    context = state.get("context", "")
    if code := state.get("active_group"):
        context += f"\n- Last open shared cart: invite code {code}. Verify with view_group_order."
    if state.get("limits"):
        context += f"\n- Current order restrictions: {json.dumps(state['limits'])}"
    system = SystemMessage(SYSTEM_PROMPT.format(context=context))
    steps = state.get("steps", 0) + 1
    if steps > settings.agent_max_steps:
        return _finish(
            state,
            {"steps": steps},
            "Sorry, I couldn't finish that. Could you rephrase or narrow it down?",
            replaced=False,
            streamed=False,
        )
    response: AIMessage = await llm.ainvoke([system, *_model_history(state["messages"])])
    usage = getattr(response, "usage_metadata", None) or {}
    update: dict = {
        "steps": steps,
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)),
    }
    if response.tool_calls:
        update["messages"] = [response]
        return update

    reply = message_text(response.content)
    replacement = None
    if not state.get("pending") and asks_to_place(reply):
        # The model is asking for a yes that nothing can honour: show a real preview first, once.
        if not state.get("preview_forced") and not state.get("active_group"):
            _emit("replace", {"text": ""})
            forced = AIMessage("", tool_calls=[{"name": "preview_order", "args": {}, "id": uuid4().hex}])
            return {**update, "messages": [forced], "preview_forced": True}
        replacement = NO_PREVIEW_REPLY
    elif not _has_tool_results(state) and ungrounded_amounts(reply, _grounding(state, system)):
        # Prices quoted before any search came from the model's imagination, not from Twiggy's menu.
        replacement = vague_question(text) if is_vague_request(text) else NO_DATA_REPLY
    return _finish(state, update, replacement or reply, replaced=replacement is not None, message=response)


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


async def _ask_to_cancel(tools: dict, order_id: str) -> tuple[dict | None, str]:
    """Look the order up (read-only) so the question names it. Returns (pending_cancel, why_not)."""
    order_id = order_id.strip().upper()
    if not ORDER_ID.fullmatch(order_id):
        return None, "use the exact order id (ORD- plus 8 characters) from the context or track_order."
    detail = ""
    if lookup := tools.get("track_order"):
        call = {"id": uuid4().hex, "name": "track_order", "args": {"order_id": order_id}}
        text, order, ok = await _invoke_tool(lookup, call)
        if not ok or not order:
            return None, text[:300]
        if not order.get("cancellable"):
            return None, f"order {order_id} is {order.get('status')} and can no longer be cancelled."
        detail = f" from {order['restaurant_name']} (₹{order['total']})"
    question = f"Cancel order {order_id}{detail}? Reply yes to cancel it, or no to keep it."
    return {"order_id": order_id, "question": question}, ""


async def _closed_matches(tools: dict, args: dict) -> list[str]:
    """Names of closed restaurants that match a search which found nothing open (read-only retry)."""
    search = tools.get("search_restaurants")
    if search is None:
        return []
    call = {"id": uuid4().hex, "name": "search_restaurants"}
    _, found, ok = await _invoke_tool(search, {**call, "args": {**args, "include_closed": True, "limit": 5}})
    if not ok or not found or found.get("partial_match"):
        return []
    return [r["name"] for r in found.get("restaurants", []) if r.get("is_open") is False]


def _show_preview(name: str, args: dict, preview: dict) -> dict:
    if name == "preview_group_order":
        preview = {**preview, "group_code": args["share_code"]}
    _emit("preview", preview)
    return {
        "confirmation_id": preview["confirmation_id"],
        "total": preview["total"],
        "requires_ack": preview.get("requires_explicit_ack", False),
        "tool": name,
        "args": args,
    }


async def tools_node(state: GenieState, config) -> dict:
    tools: dict = await config["configurable"]["get_tools"]()
    last: AIMessage = state["messages"][-1]
    pending = state.get("pending")
    pending_cancel = state.get("pending_cancel")
    active_group = state.get("active_group")
    order_block = state["order_block"]
    cart_edit_failed = state["cart_edit_failed"]
    limits = state.get("limits", {})
    notice = state.get("notice")
    closed_notice = state.get("closed_notice")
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
        changes_order = name in CART_TOOLS | GROUP_EDITS | PREVIEW_TOOLS
        if limits != previous_limits or blocked or changes_order:
            pending, notice = None, None
        _emit("tool_call", {"id": call["id"], "name": name, "args": args})

        if name == "place_order":
            blocked = "BLOCKED_BY_GENIE: only the user can confirm a preview. Ask and stop."
        elif order_block and changes_order and not blocked:
            blocked = f"BLOCKED_BY_GENIE: {order_block}"
        elif name in PREVIEW_TOOLS and cart_edit_failed and not blocked:
            blocked = "BLOCKED_BY_GENIE: the cart edit failed. Correct it before previewing."
        elif name == "cancel_order" and not confirms_cancellation(
            _last_human(state), str(args.get("order_id", ""))
        ):
            asked, why_not = await _ask_to_cancel(tools, str(args.get("order_id", "")))
            if asked:
                # One yes can authorise only one action, so a cancellation question replaces any preview.
                pending, pending_cancel, notice = None, asked, None
                order_block = "A cancellation is waiting for the user's yes or no. Stop and wait."
                blocked = (
                    "BLOCKED_BY_GENIE: the user is being asked to confirm this cancellation. "
                    "Do not ask it yourself; tell them briefly to answer yes or no."
                )
            else:
                blocked = f"BLOCKED_BY_GENIE: {why_not}"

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
        elif name in GROUP_EDITS or name == "view_group_order":
            if name in GROUP_EDITS:
                cart_edit_failed = not ok
            if ok and structured:
                active_group = structured["share_code"] if structured["status"] == "OPEN" else None
                _emit("group", structured)
        elif ok and name in {"search_dishes", "search_restaurants"} and structured:
            if structured["partial_match"] or structured["count"] == 0:
                order_block = "No exact match. Ask the user to choose an alternative and stop."
                pending, notice = None, None
                closed = []
                if name == "search_restaurants" and not args.get("include_closed"):
                    closed = await _closed_matches(tools, args)
                if closed:
                    listed = " and ".join(closed[:2])
                    order_block = (
                        f"{listed} cannot take orders right now. Offer an open alternative and stop."
                    )
                    closed_notice = f"{listed} {'is' if len(closed) == 1 else 'are'} closed right now."
                    text = f"CLOSED_NOW: {listed}. {text}"
        elif ok and name in PREVIEW_TOOLS and structured:
            pending = _show_preview(name, args, structured)
            pending_cancel = None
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
        "pending_cancel": pending_cancel,
        "order_block": order_block,
        "cart_edit_failed": cart_edit_failed,
        "limits": limits,
        "tool_calls": len(last.tool_calls),
        "notice": notice,
        "closed_notice": closed_notice,
        "active_group": active_group,
    }


def build_graph(checkpointer=None):
    g = StateGraph(GenieState)
    g.add_node("prepare", prepare)
    g.add_node("checkout", checkout)
    g.add_node("cancel", cancel)
    g.add_node("agent", agent)
    g.add_node("tools", tools_node)
    g.add_edge(START, "prepare")
    g.add_conditional_edges(
        "prepare", _after_prepare, {"checkout": "checkout", "cancel": "cancel", "agent": "agent"}
    )
    g.add_edge("checkout", END)
    g.add_edge("cancel", END)
    g.add_conditional_edges("agent", _route_after_agent, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile(checkpointer=checkpointer or MemorySaver())


graph = build_graph()
