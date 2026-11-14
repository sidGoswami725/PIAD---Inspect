"""Model engine of the local language-model server: verified loading, chat-template prompting with tools, greedy
generation on one long-lived GPU thread, and parsing of the model's tool calls."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path

from piad_ec import PROJECT_ROOT
from piad_ec.inference.gpu_thread import GpuThread

log = logging.getLogger("piad_ec.llm_server")
_TOOL_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


class EngineError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def parse_output(text: str) -> tuple[str | None, list[dict]]:
    """Split generated text into plain content and OpenAI-style tool calls (Qwen3 emits <tool_call>{json}</tool_call>).
    A block that is not valid JSON with a string ``name`` is kept as text, not executed."""
    calls = []
    for m in _TOOL_CALL.finditer(text):
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("name"), str):
            continue
        args = obj.get("arguments", {})
        calls.append({"id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                      "function": {"name": obj["name"], "arguments": json.dumps(args if isinstance(args, dict) else {})}})
    rest = _TOOL_CALL.sub("", text).strip() if calls else text.strip()
    return (rest or None), calls


def to_template_messages(messages: list[dict]) -> list[dict]:
    """OpenAI chat messages -> the structure the Qwen3 chat template expects (tool-call arguments as objects)."""
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            raise EngineError(400, "invalid_message", f"unsupported role {role!r}")
        c = m.get("content")
        if isinstance(c, list):                              # content parts: keep text parts only
            c = "".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        mm = {"role": role, "content": c or ""}
        if role == "assistant" and m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                f = tc.get("function") or {}
                args = f.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args or "{}")
                    except ValueError:
                        args = {}
                tcs.append({"type": "function", "function": {"name": f.get("name"), "arguments": args or {}}})
            mm["tool_calls"] = tcs
        out.append(mm)
    return out


class QwenEngine:
    """Loads the pinned model once; ``generate`` is serialised on the process's GPU thread."""

    def __init__(self, cfg: dict, *, verify: bool = True):
        self.cfg = cfg
        self.model_id = cfg["model"]["id"]
        self.limits = cfg["limits"]
        self.ready = False
        self.error: str | None = None
        self.load_s: float | None = None
        self.gpu = GpuThread("llm-gpu")
        self._waiting = 0
        self._lock = threading.Lock()
        self.served = self.refused_busy = 0
        self._verify = verify

    # ------------------------------------------------------------------ load
    def load(self) -> None:
        t0 = time.monotonic()
        d = Path(self.cfg["model"]["dir"])
        d = d if d.is_absolute() else PROJECT_ROOT / d
        if not d.is_dir():
            raise EngineError(503, "model_missing", f"model directory not found ({self.cfg['model']['dir']}); see docs/MODEL_SETUP.md")
        if self._verify:
            for name, want in self.cfg["model"]["files"].items():
                p = d / name
                if not p.is_file() or sha256_file(p) != want:
                    raise EngineError(503, "model_changed", f"{name}: missing or SHA-256 differs from the pinned file")
        self.gpu.run(self._load, d)
        self.load_s = time.monotonic() - t0
        self.ready = True
        log.info("language model ready", extra={"model": self.model_id, "load_s": round(self.load_s, 1)})

    def _load(self, d: Path) -> None:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        dev = self.cfg["model"].get("device", "cuda")
        if dev.startswith("cuda"):
            lim = float(self.limits.get("gpu_memory_limit_gb") or 0)
            if lim:
                total = torch.cuda.get_device_properties(0).total_memory / 2**30
                torch.cuda.set_per_process_memory_fraction(min(1.0, lim / total), 0)
        self.tok = AutoTokenizer.from_pretrained(d)
        self.model = AutoModelForCausalLM.from_pretrained(d, dtype=getattr(torch, self.cfg["model"].get("dtype", "bfloat16")))
        self.model.to(dev)                                   # (no device_map: avoids the extra 'accelerate' dependency)
        self.model.eval()
        self.device = dev
        self._generate([{"role": "user", "content": "Say OK."}], None, 4, 30)      # warm-up (not recorded)

    # ------------------------------------------------------------------ generate
    def generate(self, messages: list[dict], tools: list[dict] | None, max_tokens: int | None) -> dict:
        if not self.ready:
            raise EngineError(503, "not_ready", self.error or "the model is not loaded")
        with self._lock:
            if self._waiting >= int(self.limits.get("max_waiting", 2)) + 1:
                self.refused_busy += 1
                raise EngineError(429, "busy", "the language-model server is busy; try again shortly")
            self._waiting += 1
        try:
            mnt = min(int(max_tokens or self.limits["max_new_tokens"]), int(self.limits["max_new_tokens"]))
            res, wait_ms = self.gpu.run_timed(self._generate, to_template_messages(messages), tools, mnt,
                                              float(self.limits["max_time_s"]))
            self.served += 1
            res["queue_ms"] = round(wait_ms, 1)
            return res
        finally:
            with self._lock:
                self._waiting -= 1

    def _generate(self, messages, tools, max_new_tokens, max_time) -> dict:
        import torch
        t0 = time.perf_counter()
        prompt = self.tok.apply_chat_template(messages, tools=tools or None, add_generation_prompt=True, tokenize=False)
        ids = self.tok(prompt, return_tensors="pt").to(self.device)
        n_in = int(ids["input_ids"].shape[1])
        if n_in > int(self.limits["max_input_tokens"]):
            raise EngineError(413, "prompt_too_long", f"prompt has {n_in} tokens (limit {self.limits['max_input_tokens']})")
        with torch.inference_mode():
            out = self.model.generate(**ids, max_new_tokens=max_new_tokens, max_time=max_time, do_sample=False,
                                      temperature=None, top_p=None, top_k=None,
                                      pad_token_id=self.tok.pad_token_id or self.tok.eos_token_id)
        new = out[0, n_in:]
        text = self.tok.decode(new, skip_special_tokens=True)
        n_out = int(new.shape[0])
        eos = new.numel() > 0 and int(new[-1]) in _eos_ids(self.tok, self.model)
        content, calls = parse_output(text)
        finish = "tool_calls" if calls else ("stop" if eos or n_out < max_new_tokens else "length")
        return {"content": content, "tool_calls": calls, "finish_reason": finish,
                "usage": {"prompt_tokens": n_in, "completion_tokens": n_out, "total_tokens": n_in + n_out},
                "generate_ms": round((time.perf_counter() - t0) * 1e3, 1)}

    def memory(self) -> dict:
        try:
            import torch
            if not torch.cuda.is_available():
                return {"available": False}
            return {"available": True, "allocated_mib": round(torch.cuda.memory_allocated() / 2**20),
                    "reserved_mib": round(torch.cuda.memory_reserved() / 2**20),
                    "max_allocated_mib": round(torch.cuda.max_memory_allocated() / 2**20),
                    "limit_gib": self.limits.get("gpu_memory_limit_gb")}
        except Exception as e:  # noqa: BLE001
            return {"available": False, "error": type(e).__name__}


def _eos_ids(tok, model) -> set:
    ids = set()
    for v in (tok.eos_token_id, getattr(model.generation_config, "eos_token_id", None)):
        if isinstance(v, int):
            ids.add(v)
        elif isinstance(v, (list, tuple)):
            ids.update(int(x) for x in v)
    return ids
