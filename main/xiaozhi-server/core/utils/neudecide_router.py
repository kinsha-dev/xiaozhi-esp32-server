"""NeuDecide as a layer between a voice command and the action it triggers.

NeuDecide (neuphonic/neudecide, Apache 2.0, 43 MB, runs offline on the CPU) turns the spoken audio plus the list of tool
schemas straight into a tool call. When it picks a tool, the turn runs that tool directly and skips the LLM's tool choice;
when it returns nothing, or anything unsafe or unknown, the turn goes to the LLM as before.

On or off: the file `neudecide_on` in the voice box data dir (touch it to turn on, delete it to turn off; no restart).
The model is gated on Hugging Face: accept access on its page and run `hf auth login` once; until then this layer stays
out of the way (one warning, no retries until restart).
"""
import asyncio
import json
import os
import time
from pathlib import Path

from core.utils import audio_device

TAG = __name__
FLAG = "neudecide_on"
TIMEOUT = float(os.environ.get("NEUDECIDE_TIMEOUT", "4"))
# Tools that act on the Mac, send messages or spend money are never run from a guess: they keep going through the LLM.
NEVER_DIRECT = {
    "computer_use", "browser_task", "feature_builder", "job_apply", "whatsapp", "whatsapp_reader", "mac_control",
    "handle_exit_intent", "change_role", "cursor_task", "pi_task",
}
_state = {"model": None, "dead": False}


def enabled() -> bool:
    return (audio_device._dir() / FLAG).exists()


def set_enabled(on: bool) -> bool:
    path = audio_device._dir() / FLAG
    if on:
        path.touch()
    else:
        path.unlink(missing_ok=True)
    return enabled()


def _load():
    if _state["model"] is None:
        from neudecide import NeuDecide  # imported late: the layer is optional

        _state["model"] = NeuDecide.from_pretrained()
    return _state["model"]


def tool_schemas(conn) -> list:
    """The schemas of the tools NeuDecide may choose from (OpenAI function format flattened to name/description/parameters)."""
    out = []
    for item in conn.func_handler.get_functions() or []:
        fn = item.get("function", item)
        if fn.get("name") and fn["name"] not in NEVER_DIRECT:
            out.append({"name": fn["name"], "description": fn.get("description", ""),
                        "parameters": fn.get("parameters") or {"type": "object", "properties": {}}})
    return out


def valid_call(call, schemas) -> bool:
    if not isinstance(call, dict) or not isinstance(call.get("arguments", {}), dict):
        return False
    schema = next((s for s in schemas if s["name"] == call.get("name")), None)
    if schema is None:
        return False
    params = schema["parameters"]
    args = call.get("arguments", {})
    props = params.get("properties", {})
    if any(k not in props for k in args):
        return False
    return all(k in args for k in params.get("required", []))


def decide(pcm: bytes, schemas: list, model=None) -> list:
    import numpy as np

    audio = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=np.int16)
    return (model or _load()).generate(audio, schemas, sample_rate=16000)


async def route(conn, pcm: bytes | None):
    """The tool call NeuDecide picked for this utterance, as {"name", "arguments"}, or None to let the LLM handle it."""
    if _state["dead"] or not pcm or not enabled():
        return None
    try:
        schemas = tool_schemas(conn)
        if not schemas:
            return None
        start = time.monotonic()
        calls = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, decide, pcm, schemas), TIMEOUT)
        took = time.monotonic() - start
        call = calls[0] if calls else None
        conn.logger.bind(tag=TAG).info(f"NeuDecide {took:.2f}s -> {json.dumps(call) if call else 'no tool'}")
        if call and len(calls) == 1 and valid_call(call, schemas):
            return {"name": call["name"], "arguments": call.get("arguments", {})}
    except asyncio.TimeoutError:
        conn.logger.bind(tag=TAG).warning("NeuDecide timed out; using the LLM")
    except Exception as e:  # not installed, gated model, bad audio: never break the voice turn
        _state["dead"] = isinstance(e, (ImportError, OSError)) or "gated" in str(e).lower() or "401" in str(e)
        conn.logger.bind(tag=TAG).warning(f"NeuDecide unavailable ({type(e).__name__}); using the LLM")
    return None
