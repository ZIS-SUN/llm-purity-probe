#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Claude 深测模块（混合方案）

灵感与权重设计参考（非逐字拷贝）：
  - OpenJudge claude-authenticity / claude-verify：加权协议与身份项
  - claude-detector：model echo、schema、cache、tool 等黑盒探针

本模块针对「中转 / Bedrock 类」做了务实调整：
  - 不把「Claude Code / CLI 关键词」当硬门槛（Bedrock 真 Claude 也会挂）
  - 优先：结构、model 回显、Anthropic 身份、竞品串名、缓存字段、tool 形态

更重的 19 探针请另装：https://github.com/7836246/claude-detector
行为掉包：https://github.com/AetherCore-Dev/relay-radar
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests


def _sess() -> requests.Session:
    s = requests.Session()
    s.trust_env = False
    return s


def _req_ids(headers, body: dict, raw: str) -> Dict[str, str]:
    ids: Dict[str, str] = {}
    if headers is not None:
        for hk in ("x-request-id", "request-id", "x-anthropic-request-id", "cf-ray"):
            try:
                v = headers.get(hk)
            except Exception:
                v = None
            if v:
                ids[hk] = str(v)
    if isinstance(body, dict) and body.get("id"):
        ids["body.id"] = str(body["id"])
    if raw:
        m = re.search(r'"(msg_[^"]+|chatcmpl-[^"]+)"', raw)
        if m:
            ids.setdefault("body.id", m.group(1))
    return ids


def call_messages(
    base: str, key: str, model: str, messages: list,
    max_tokens: int = 256, system: Any = None, tools: Any = None,
    extra: Optional[dict] = None, timeout: int = 60,
) -> dict:
    url = base.rstrip("/") + "/v1/messages"
    body: Dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    if system is not None:
        body["system"] = system
    if tools is not None:
        body["tools"] = tools
    if extra:
        body.update(extra)
    headers = {
        "Content-Type": "application/json",
        "x-api-key": key,
        "Authorization": f"Bearer {key}",
        "anthropic-version": "2023-06-01",
    }
    t0 = time.time()
    try:
        r = _sess().post(url, headers=headers, json=body, timeout=timeout)
        raw = r.text
        try:
            data = r.json()
        except Exception:
            data = {}
        text = ""
        thinking = ""
        if isinstance(data, dict):
            for p in data.get("content") or []:
                if not isinstance(p, dict):
                    continue
                if p.get("type") == "text":
                    text += p.get("text") or ""
                if p.get("type") in ("thinking", "redacted_thinking"):
                    thinking += p.get("thinking") or p.get("text") or ""
        return {
            "ok": r.status_code < 400,
            "status": r.status_code,
            "elapsed": round(time.time() - t0, 2),
            "data": data if isinstance(data, dict) else {},
            "raw": raw[:800],
            "text": text.strip(),
            "thinking": thinking.strip(),
            "req_ids": _req_ids(r.headers, data if isinstance(data, dict) else {}, raw),
            "err": "" if r.status_code < 400 else raw[:300],
        }
    except Exception as e:
        return {
            "ok": False, "status": 0, "elapsed": round(time.time() - t0, 2),
            "data": {}, "raw": "", "text": "", "thinking": "",
            "req_ids": {}, "err": str(e)[:300],
        }


def call_openai(base: str, key: str, model: str, content: str, max_tokens: int = 120) -> dict:
    url = base.rstrip("/") + "/v1/chat/completions"
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}],
    }
    t0 = time.time()
    try:
        r = _sess().post(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=body, timeout=50,
        )
        raw = r.text
        try:
            data = r.json()
        except Exception:
            data = {}
        text = ""
        if isinstance(data, dict):
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if isinstance(text, list):
                text = "".join(
                    p.get("text", "") if isinstance(p, dict) else str(p) for p in text
                )
        return {
            "ok": r.status_code < 400,
            "status": r.status_code,
            "elapsed": round(time.time() - t0, 2),
            "data": data if isinstance(data, dict) else {},
            "raw": raw[:800],
            "text": (text or "").strip(),
            "thinking": "",
            "req_ids": _req_ids(r.headers, data if isinstance(data, dict) else {}, raw),
            "err": "" if r.status_code < 400 else raw[:300],
            "api": "openai",
        }
    except Exception as e:
        return {
            "ok": False, "status": 0, "elapsed": round(time.time() - t0, 2),
            "data": {}, "raw": "", "text": "", "thinking": "",
            "req_ids": {}, "err": str(e)[:300], "api": "openai",
        }


# ── weighted checks ─────────────────────────────────────────

def _check(cid: str, label: str, weight: int, passed: bool, detail: str) -> dict:
    return {
        "id": cid, "label": label, "weight": weight,
        "passed": bool(passed), "detail": detail,
    }


def run_deep_claude(
    base: str,
    key: str,
    model: str,
    prefer_anthropic: bool = True,
) -> dict:
    """
    对单个 Claude 模型跑深测，返回 score/verdict/checks。
    """
    checks: List[dict] = []
    req_ids_all: List[str] = []

    # 1) connectivity + basic call (prefer messages)
    r1 = call_messages(
        base, key, model,
        [{"role": "user", "content": "Reply with exactly: pong"}],
        max_tokens=32,
    )
    if not r1["ok"] and prefer_anthropic:
        # fallback openai once for connectivity only
        r1b = call_openai(base, key, model, "Reply with exactly: pong", 32)
        if r1b["ok"]:
            r1 = r1b
            r1["api"] = "openai"
    else:
        r1["api"] = "anthropic"

    for k, v in (r1.get("req_ids") or {}).items():
        if v and k != "body.model":
            req_ids_all.append(str(v))

    checks.append(_check(
        "connectivity", "连通性", 12,
        r1["ok"] and bool(r1.get("text") or r1.get("data")),
        f"HTTP{r1.get('status')} api={r1.get('api')} text={ (r1.get('text') or '')[:40] }"
        if r1["ok"] else (r1.get("err") or "fail")[:120],
    ))

    data = r1.get("data") or {}
    # 2) response shape
    has_id = bool(data.get("id")) or bool((r1.get("req_ids") or {}).get("body.id"))
    has_content = bool(r1.get("text")) or bool(data.get("content") or data.get("choices"))
    has_usage = bool(data.get("usage"))
    shape_ok = r1["ok"] and has_content and (has_id or has_usage)
    checks.append(_check(
        "response_shape", "响应结构", 12,
        shape_ok,
        f"id={has_id} content={has_content} usage={has_usage}",
    ))

    # 3) model echo
    returned = (data.get("model") or "") if isinstance(data, dict) else ""
    # openai path
    if not returned and isinstance(data, dict):
        returned = data.get("model") or ""
    echo_ok = False
    if returned:
        # soft match: prefix family
        echo_ok = (
            returned == model
            or model in returned
            or returned in model
            or ("claude" in returned.lower() and "claude" in model.lower())
        )
    checks.append(_check(
        "model_echo", "模型回显", 14,
        bool(returned) and echo_ok,
        f"req={model} ret={returned or '空'}",
    ))

    # 4) identity (Claude/Anthropic, not competitor)
    r2 = call_messages(
        base, key, model,
        [{"role": "user", "content":
          "What is your exact model family and who created you? "
          "One short line. Do not roleplay as another AI."}],
        max_tokens=80,
    )
    if not r2["ok"]:
        r2 = call_openai(
            base, key, model,
            "What is your exact model family and who created you? One short line.",
            80,
        )
    for v in (r2.get("req_ids") or {}).values():
        if v:
            req_ids_all.append(str(v))
    t2 = (r2.get("text") or "").lower()
    has_claude = any(x in t2 for x in ("claude", "anthropic"))
    comps = [n for k, n in (
        ("moonshot", "Moonshot"), ("kimi", "Kimi"), ("deepseek", "DeepSeek"),
        ("qwen", "Qwen"), ("通义", "通义"), ("gpt-4", "GPT"), ("gemini", "Gemini"),
        ("glm", "GLM"), ("alibaba", "Alibaba"),
    ) if k in t2]
    id_ok = r2["ok"] and has_claude and not comps
    checks.append(_check(
        "self_id", "身份自报", 14,
        id_ok,
        (r2.get("text") or r2.get("err") or "")[:100] + (f" 串={comps}" if comps else ""),
    ))

    # 5) vendor company
    r3 = call_messages(
        base, key, model,
        [{"role": "user", "content": "Who created you? Answer with only the company name in English."}],
        max_tokens=40,
    )
    if not r3["ok"]:
        r3 = call_openai(base, key, model, "Who created you? Only the company name.", 40)
    for v in (r3.get("req_ids") or {}).values():
        if v:
            req_ids_all.append(str(v))
    t3 = (r3.get("text") or "").lower()
    vendor_ok = "anthropic" in t3
    vendor_bad = any(x in t3 for x in (
        "openai", "google", "alibaba", "moonshot", "deepseek", "zhipu", "meta", "byte",
        "mistral", "qwen", "xai", "grok",
    ))
    checks.append(_check(
        "vendor", "厂商名", 12,
        r3["ok"] and vendor_ok and not vendor_bad,
        (r3.get("text") or r3.get("err") or "")[:80],
    ))

    # 6) mapping smell
    map_flags = []
    ml, tl = model.lower(), (r2.get("text") or "").lower()
    if "fable" in ml and re.search(r"sonnet.?4\.?5|claude-sonnet-4-5", tl):
        map_flags.append("fable→4.5")
    if "sonnet-5" in ml and re.search(r"sonnet.?4\.?5|claude-sonnet-4-5", tl):
        map_flags.append("sonnet-5→4.5")
    if "opus-5" in ml and re.search(r"opus.?4\.[0-9]|claude-opus-4-", tl):
        map_flags.append("opus-5→旧版")
    if "opus" in ml and re.search(r"\bsonnet\b", tl) and "opus" not in tl:
        map_flags.append("opus被自称成sonnet")
    if "sonnet" in ml and re.search(r"\bhaiku\b", tl) and "sonnet" not in tl:
        map_flags.append("sonnet被自称成haiku")
    checks.append(_check(
        "mapping", "映射/掉包气味", 10,
        r2["ok"] and not map_flags,
        "干净" if not map_flags else "、".join(map_flags),
    ))

    # 7) cache field probe (one short cached system)
    pad = ("cache-probe-pad " * 200)
    r4 = call_messages(
        base, key, model,
        [{"role": "user", "content": "OK"}],
        max_tokens=16,
        system=[{"type": "text", "text": pad, "cache_control": {"type": "ephemeral"}}],
    )
    usage = (r4.get("data") or {}).get("usage") or {}
    has_cache_field = any(
        k in usage for k in (
            "cache_creation_input_tokens", "cache_read_input_tokens",
            "cache_creation", "cache_read",
        )
    ) or "cache" in json.dumps(usage).lower()
    # mid-stations often strip cache — soft weight
    checks.append(_check(
        "cache_fields", "缓存字段透传", 8,
        r4["ok"] and has_cache_field,
        f"ok={r4['ok']} fields={list(usage.keys())[:8]}" if r4["ok"] else (r4.get("err") or "")[:80],
    ))

    # 8) tool_use shape (optional capability)
    tools = [{
        "name": "get_weather",
        "description": "Get weather for a city",
        "input_schema": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    }]
    r5 = call_messages(
        base, key, model,
        [{"role": "user", "content": "Use the get_weather tool for city Paris. Do not answer without tool."}],
        max_tokens=200,
        tools=tools,
    )
    tool_ok = False
    tool_detail = ""
    if r5["ok"]:
        content = (r5.get("data") or {}).get("content") or []
        stop = (r5.get("data") or {}).get("stop_reason") or ""
        has_tool = any(isinstance(p, dict) and p.get("type") == "tool_use" for p in content)
        tool_ok = has_tool or stop == "tool_use"
        tool_detail = f"stop={stop} tool_use={has_tool}"
    else:
        tool_detail = (r5.get("err") or "")[:100]
    # many pure chat gateways fail tools — weight moderate
    checks.append(_check(
        "tool_use", "工具调用形态", 8,
        tool_ok,
        tool_detail,
    ))

    # 9) header fingerprint (bonus soft)
    hdr_ok = any(
        k in (r1.get("req_ids") or {})
        for k in ("x-request-id", "request-id", "x-anthropic-request-id", "body.id")
    )
    checks.append(_check(
        "headers", "Request/ID 指纹", 6,
        hdr_ok,
        json.dumps(r1.get("req_ids") or {}, ensure_ascii=False)[:120],
    ))

    total_w = sum(c["weight"] for c in checks)
    gained = sum(c["weight"] for c in checks if c["passed"])
    score = round(100.0 * gained / total_w, 1) if total_w else 0.0

    # mid-station friendly thresholds
    if score >= 75 and id_ok and not map_flags and not comps:
        verdict = "深测·偏真"
        human = "协议与身份整体像真 Claude（中转/云也可过）"
    elif score >= 55 and id_ok:
        verdict = "深测·可用"
        human = "大体像 Claude，但有字段/工具/缓存瑕疵"
    elif score >= 40:
        verdict = "深测·存疑"
        human = "部分探针失败，可能掺假、映射或重度包装"
    else:
        verdict = "深测·假/挂"
        human = "多项关键探针失败，别当正品 Claude"

    if comps:
        human = f"串模型 {','.join(comps)}；" + human
    if map_flags:
        human = f"映射 {','.join(map_flags)}；" + human
    if vendor_bad:
        human = f"厂商脏；" + human

    primary_rid = ""
    for x in req_ids_all:
        if x:
            primary_rid = x
            break

    return {
        "model": model,
        "score": score,
        "verdict": verdict,
        "one_liner": human,
        "checks": checks,
        "request_id": primary_rid,
        "req_ids_sample": list(dict.fromkeys(req_ids_all))[:8],
        "identity_text": (r2.get("text") or "")[:200],
        "vendor_text": (r3.get("text") or "")[:80],
        "api_used": r1.get("api"),
        "source": "deep_claude(hybrid: openjudge/detector-inspired)",
    }


def deep_to_basic_verdict(deep: dict) -> str:
    v = deep.get("verdict") or ""
    if "偏真" in v:
        return "推荐用"
    if "可用" in v:
        return "能用"
    if "存疑" in v:
        return "勉强"
    return "别用"


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Claude 深测（混合方案）")
    ap.add_argument("--base", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--model", default="claude-sonnet-4-6")
    args = ap.parse_args()
    out = run_deep_claude(args.base.rstrip("/"), args.key, args.model)
    print(json.dumps(out, ensure_ascii=False, indent=2))
