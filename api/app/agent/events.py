"""UI events emitted from inside a running Genie graph."""

from langgraph.config import get_stream_writer


def emit(event: str, data: dict) -> None:
    try:
        get_stream_writer()({"event": event, "data": data})
    except Exception:  # not streaming (e.g. unit tests calling ainvoke)
        pass
