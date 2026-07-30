#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
llm-purity-probe — 多厂商 LLM 中转/官方 API 纯净度 + 质量 + 缓存探针

支持：Claude / GPT / Gemini / DeepSeek / Kimi / GLM / Qwen
渠道：OpenAI 兼容、Anthropic Messages、AWS Bedrock 中转、各官方 endpoint
输出：人话终端结论 + JSON + PDF（默认 ~/Downloads/llm_purity_probe/<host>/）

混合架构（Hybrid）：
  - 多厂商：本仓库基础探针
  - Claude 深测：scripts/deep_claude.py（借鉴 OpenJudge / claude-detector 思路）
  - 更重真伪：可外挂 claude-detector / relay-radar（见 references/HYBRID.md）

依赖：pip install requests reportlab
"""

from __future__ import annotations

import argparse
import json
import random
import re
import string
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
CATALOG_PATH = ROOT / "references" / "model_catalog.json"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


# ── helpers ─────────────────────────────────────────────────

def _http() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # 忽略本机坏代理
    return s


def load_catalog() -> dict:
    if CATALOG_PATH.exists():
        return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return {"families": {}, "presets": {}, "channels": {}, "id_guess_rules": []}


def host_of(base: str) -> str:
    raw = base.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        host = (urlparse(raw).netloc or "").split("@")[-1]
    except Exception:
        host = ""
    if not host:
        host = raw.replace("https://", "").replace("http://", "").split("/")[0]
    return host.replace(":", "_").strip(".") or "unknown"


def default_out_dir(base: str = "") -> Path:
    root = Path.home() / "Downloads" / "llm_purity_probe"
    return root / host_of(base) if base else root


def normalize_base(base: str) -> str:
    b = base.rstrip("/")
    for suf in ("/v1/chat/completions", "/v1/messages", "/v1"):
        if b.endswith(suf):
            b = b[: -len(suf)]
    return b.rstrip("/")


def short(model: str) -> str:
    return (model or "")[:32]


def mask_key(key: str) -> str:
    if not key or len(key) < 12:
        return "***"
    return key[:6] + "…" + key[-4:]


def guess_family(model: str, catalog: dict) -> str:
    ml = (model or "").lower()
    for rule in catalog.get("id_guess_rules") or []:
        for m in rule.get("match") or []:
            if m.lower() in ml:
                return rule["family"]
    return "unknown"


def no_temperature(model: str, family_cfg: dict) -> bool:
    ml = (model or "").lower()
    for s in family_cfg.get("no_temperature_substrings") or []:
        if s.lower() in ml:
            return True
    # common reasoning models
    if any(x in ml for x in ("o1", "o3", "o4", "reasoner", "r1")):
        return True
    return False


def extract_req_ids(headers, body: dict, raw: str) -> Dict[str, str]:
    ids: Dict[str, str] = {}
    if headers is not None:
        for hk in (
            "x-request-id", "request-id", "x-anthropic-request-id",
            "cf-ray", "openai-request-id", "x-requestid",
            "x-amzn-requestid", "x-amzn-trace-id",
        ):
            try:
                v = headers.get(hk)
            except Exception:
                v = None
            if v:
                ids[hk] = str(v)
    if isinstance(body, dict):
        if body.get("id"):
            ids["body.id"] = str(body["id"])
        if body.get("request_id"):
            ids["body.request_id"] = str(body["request_id"])
        err = body.get("error") if isinstance(body.get("error"), dict) else {}
        msg = str(err.get("message") or "")
        m = re.search(r"request id[:\s]+([A-Za-z0-9_\-:.]+)", msg, re.I)
        if m:
            ids["error.message_request_id"] = m.group(1)
        if err.get("request_id"):
            ids["error.request_id"] = str(err["request_id"])
        if body.get("model"):
            ids["body.model"] = str(body["model"])
    if raw:
        m = re.search(r'"(msg_[^"]+|chatcmpl-[^"]+|req_[^"]+)"', raw)
        if m and "body.id" not in ids:
            ids["re.body_id"] = m.group(1)
    return ids


def primary_req_id(ids: dict) -> str:
    for k in (
        "body.id", "re.body_id", "x-request-id", "request-id",
        "x-anthropic-request-id", "openai-request-id",
        "error.message_request_id", "error.request_id", "cf-ray",
    ):
        if ids.get(k):
            return str(ids[k])
    for k, v in (ids or {}).items():
        if isinstance(v, str) and v and not k.startswith("body.model"):
            return v
    return ""


# ── API calls ───────────────────────────────────────────────

def call_openai(
    base: str, key: str, model: str, content: str,
    max_tokens: int = 80, timeout: int = 45, family_cfg: Optional[dict] = None,
) -> dict:
    url = base.rstrip("/") + "/v1/chat/completions"
    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": max_tokens,
    }
    if not no_temperature(model, family_cfg or {}):
        payload["temperature"] = 0
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    t0 = time.time()
    last = ""
    sess = _http()
    for attempt in range(2):
        try:
            r = sess.post(url, headers=headers, json=payload, timeout=timeout)
            el = round(time.time() - t0, 2)
            raw = r.text
            try:
                d = r.json()
            except Exception:
                d = {}
            req_ids = extract_req_ids(r.headers, d if isinstance(d, dict) else {}, raw)
            if r.status_code == 429 or (r.status_code >= 500 and "Throttl" in raw):
                last = raw[:200]
                time.sleep(0.8 * (attempt + 1))
                continue
            if r.status_code == 400 and "temperature" in raw.lower() and "temperature" in payload:
                payload.pop("temperature", None)
                continue
            if r.status_code != 200:
                return {
                    "ok": False, "text": "", "elapsed": el,
                    "err": f"HTTP{r.status_code} {raw[:220]}",
                    "usage": {}, "model_field": "", "req_ids": req_ids, "api": "openai",
                }
            text = ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            if isinstance(text, list):
                text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
            return {
                "ok": True, "text": (text or "").strip(), "elapsed": el, "err": "",
                "usage": d.get("usage") or {}, "model_field": d.get("model") or "",
                "req_ids": req_ids, "api": "openai",
            }
        except Exception as e:
            last = str(e)
            time.sleep(0.4 * (attempt + 1))
    return {
        "ok": False, "text": "", "elapsed": round(time.time() - t0, 2),
        "err": last, "usage": {}, "model_field": "", "req_ids": {}, "api": "openai",
    }


def call_anthropic(
    base: str, key: str, model: str, content: str,
    max_tokens: int = 80, timeout: int = 45,
) -> dict:
    url = base.rstrip("/") + "/v1/messages"
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}],
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    t0 = time.time()
    try:
        r = _http().post(url, headers=headers, json=payload, timeout=timeout)
        el = round(time.time() - t0, 2)
        raw = r.text
        try:
            d = r.json()
        except Exception:
            d = {}
        req_ids = extract_req_ids(r.headers, d if isinstance(d, dict) else {}, raw)
        if r.status_code != 200:
            return {
                "ok": False, "text": "", "elapsed": el,
                "err": f"HTTP{r.status_code} {raw[:220]}",
                "usage": {}, "model_field": "", "req_ids": req_ids, "api": "anthropic",
            }
        text = ""
        for p in d.get("content") or []:
            if isinstance(p, dict) and p.get("type") == "text":
                text += p.get("text") or ""
        return {
            "ok": True, "text": text.strip(), "elapsed": el, "err": "",
            "usage": d.get("usage") or {}, "model_field": d.get("model") or "",
            "req_ids": req_ids, "api": "anthropic",
        }
    except Exception as e:
        return {
            "ok": False, "text": "", "elapsed": round(time.time() - t0, 2),
            "err": str(e)[:220], "usage": {}, "model_field": "", "req_ids": {}, "api": "anthropic",
        }


def call_auto(
    base: str, key: str, model: str, content: str,
    family: str, family_cfg: dict, channel: str, dual: bool,
    max_tokens: int = 80, timeout: int = 45,
) -> dict:
    prefer_anthropic = family == "claude" or channel in (
        "official-anthropic", "aws-bedrock-mid",
    )
    order = ["anthropic", "openai"] if prefer_anthropic and dual else (
        ["anthropic"] if channel == "official-anthropic" else ["openai", "anthropic"] if dual else ["openai"]
    )
    # family prefer
    for api in family_cfg.get("prefer_apis") or []:
        if api in ("anthropic", "openai") and api not in order:
            order.append(api)

    last = None
    for api in order:
        if api == "anthropic":
            r = call_anthropic(base, key, model, content, max_tokens, timeout)
        else:
            r = call_openai(base, key, model, content, max_tokens, timeout, family_cfg)
        last = r
        if r["ok"]:
            return r
    return last or {
        "ok": False, "text": "", "elapsed": 0, "err": "no api", "usage": {},
        "model_field": "", "req_ids": {}, "api": "none",
    }


def list_models(base: str, key: str) -> dict:
    url = base.rstrip("/") + "/v1/models"
    try:
        r = _http().get(url, headers={"Authorization": f"Bearer {key}"}, timeout=25)
        if r.status_code != 200:
            # try anthropic style
            r2 = _http().get(
                url,
                headers={
                    "x-api-key": key,
                    "anthropic-version": "2023-06-01",
                    "Authorization": f"Bearer {key}",
                },
                timeout=25,
            )
            if r2.status_code != 200:
                return {"ok": False, "ids": [], "raw": r.text[:300]}
            r = r2
        data = r.json()
        items = data.get("data", data) if isinstance(data, dict) else data
        ids = []
        for m in items if isinstance(items, list) else []:
            if isinstance(m, dict) and m.get("id"):
                ids.append({"id": m["id"], "owned_by": m.get("owned_by", "—")})
        return {"ok": True, "ids": ids, "raw": ""}
    except Exception as e:
        return {"ok": False, "ids": [], "raw": str(e)}


# ── purity / quality ────────────────────────────────────────

def score_identity(text: str, model_field: str, family: str, family_cfg: dict) -> dict:
    tl = (text or "").lower()
    mf = (model_field or "").lower()
    combined = tl + " " + mf
    flags = []
    expect = [x.lower() for x in (family_cfg.get("expect_any") or [])]
    reject = [x.lower() for x in (family_cfg.get("reject_any") or [])]

    hits_expect = [e for e in expect if e in combined]
    hits_reject = []
    for r in reject:
        if r in combined:
            # avoid self-family false positive
            if family == "gpt" and r in ("gpt-4", "gpt-3") and "gpt" in expect:
                continue
            hits_reject.append(r)

    pure = True
    if hits_reject:
        pure = False
        flags.append("串模型:" + ",".join(dict.fromkeys(hits_reject)))
    if text and not hits_expect and family != "unknown":
        pure = False
        flags.append(f"未认{family}")
    elif hits_expect:
        flags.append("身份命中:" + ",".join(hits_expect[:3]))

    # mapping smell: asked for fable/sonnet-5 but claims 4.5
    return {
        "pure": pure if text else None,
        "flags": flags,
        "expect_hits": hits_expect,
        "reject_hits": hits_reject,
        "score": 3 if pure and hits_expect else (1 if hits_expect and hits_reject else 0),
        "max": 3,
    }


def check_mapping_smell(model: str, text: str) -> List[str]:
    flags = []
    tl = (text or "").lower()
    ml = (model or "").lower()
    if "fable" in ml and re.search(r"sonnet.?4\.?5|claude-sonnet-4-5", tl):
        flags.append("fable映射成4.5")
    if "sonnet-5" in ml and re.search(r"sonnet.?4\.?5|claude-sonnet-4-5", tl):
        flags.append("sonnet-5映射成4.5")
    if "opus-5" in ml and re.search(r"opus.?4\.?[0-9]|claude-opus-4-", tl):
        flags.append("opus-5映射成旧版")
    # 跨档：请求 opus 却自称 sonnet / 请求 sonnet 却自称 haiku 等
    if "opus" in ml and re.search(r"\bsonnet\b", tl) and "opus" not in tl:
        flags.append("opus被自称成sonnet")
    if "sonnet" in ml and re.search(r"\bhaiku\b", tl) and "sonnet" not in tl:
        flags.append("sonnet被自称成haiku")
    if "haiku-4-5" in ml and "3.5" in tl and "sonnet" in tl:
        flags.append("haiku自称3.5-sonnet")
    return flags


def probe_vendor(text: str, family_cfg: dict) -> dict:
    tl = (text or "").lower()
    ok_list = [x.lower() for x in (family_cfg.get("vendor_ok") or [])]
    bad_list = [x.lower() for x in (family_cfg.get("vendor_bad") or [])]
    # 全局脏厂商（中转混池常见）
    global_bad = [
        "mistral", "openai", "google", "alibaba", "moonshot", "deepseek",
        "zhipu", "meta", "byte", "qwen", "通义", "xai", "grok",
    ]
    ok = any(x in tl for x in ok_list) if ok_list else None
    bad = any(x in tl for x in bad_list) or any(x in tl for x in global_bad)
    # 若命中本家族 vendor_ok，不算 bad（例如 deepseek 家族答 DeepSeek）
    if ok_list and any(x in tl for x in ok_list):
        bad = any(x in tl for x in bad_list if x not in ok_list)
        # 仍排除明显跨家族
        cross = [x for x in global_bad if x in tl and not any(o in x or x in o for o in ok_list)]
        # 简单：若 ok 命中 anthropic，则 mistral/openai 等仍算 bad
        if family_cfg.get("vendor_ok") and any(
            v in [x.lower() for x in (family_cfg.get("vendor_ok") or [])]
            for v in ("anthropic",)
        ):
            bad = any(x in tl for x in global_bad if x != "anthropic")
        elif ok:
            # 已命中期望厂商则 bad 仅看 reject 列表
            bad = any(x in tl for x in bad_list)
    if bad:
        ok = False
    return {"vendor_ok": ok, "text": (text or "")[:120], "bad": bad}


def probe_crt(r: dict, quick: bool = True) -> dict:
    a = (r.get("text") or "").strip()[:40]
    ok = bool(re.search(r"0\.05", a))
    return {"score": int(ok), "max": 1 if quick else 2, "summary": "球棒对" if ok else f"球棒错({a})", "ans": a, "ok": ok}


def probe_math(r: dict) -> dict:
    a = (r.get("text") or "").strip()[:40]
    nums = re.findall(r"\d+", a.replace(",", ""))
    # accept both 17*19=323 and 73*49=3577 depending on prompt
    ok = bool(nums) and int(nums[0]) in (323, 3577)
    return {"score": int(ok), "max": 1, "summary": "算术对" if ok else f"算术错({a})", "ans": a, "ok": ok}


def human_verdict(row: dict) -> str:
    if not row.get("ok"):
        return "别用"
    pure = row.get("identity", {}).get("pure")
    mapping = row.get("mapping_flags") or []
    vendor_ok = row.get("vendor", {}).get("vendor_ok")
    if pure is False or mapping or vendor_ok is False:
        # still might work as proxy
        if row.get("crt", {}).get("ok") and row.get("math", {}).get("ok"):
            return "勉强"
        return "别用"
    if pure is True and vendor_ok is not False:
        if row.get("crt", {}).get("ok") and row.get("math", {}).get("ok"):
            return "推荐用"
        return "能用"
    if row.get("crt", {}).get("ok") or row.get("math", {}).get("ok"):
        return "能用"
    return "勉强"


def one_liner(row: dict) -> str:
    if not row.get("ok"):
        return (row.get("err") or "挂了")[:60]
    parts = []
    if row.get("mapping_flags"):
        parts.append("/".join(row["mapping_flags"]))
    flags = row.get("identity", {}).get("flags") or []
    for f in flags:
        if f.startswith("串") or f.startswith("未认") or "映射" in f:
            parts.append(f)
    if row.get("vendor", {}).get("vendor_ok") is False:
        parts.append("厂商脏:" + (row.get("vendor", {}).get("text") or "")[:20])
    if not parts:
        if row.get("verdict") == "推荐用":
            parts.append("身份对、推理正常")
        else:
            parts.append((row.get("identity", {}).get("text") or "")[:40] or "通了")
    rid = row.get("request_id") or ""
    if rid and (row.get("verdict") in ("别用", "勉强") or row.get("mapping_flags")):
        parts.append(f"id={rid[:28]}")
    return "；".join(parts)[:100]


# ── cache ───────────────────────────────────────────────────

def _cache_pad() -> str:
    chunk = ("缓存探测填充。" * 40) + (" cache pad filler. " * 40)
    return (chunk + "\n") * 6


def extract_cache_usage(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"input": 0, "output": 0, "cache_create": 0, "cache_read": 0, "fields": {}}
    u = data.get("usage") or {}
    create = u.get("cache_creation_input_tokens") or u.get("cache_creation_tokens") or 0
    read = u.get("cache_read_input_tokens") or u.get("cache_read_tokens") or 0
    inp = u.get("input_tokens") or u.get("prompt_tokens") or 0
    out = u.get("output_tokens") or u.get("completion_tokens") or 0
    ptd = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
    if isinstance(ptd, dict):
        read = read or ptd.get("cached_tokens") or ptd.get("cache_read_tokens") or 0
        create = create or ptd.get("cache_creation_tokens") or ptd.get("cache_write_tokens") or 0
    bu = u.get("billing_usage") or {}
    cu = bu.get("claude_usage") if isinstance(bu, dict) else {}
    if isinstance(cu, dict):
        create = create or cu.get("cache_creation_input_tokens") or 0
        read = read or cu.get("cache_read_input_tokens") or 0
    fields = {}

    def dig(obj, path=""):
        if isinstance(obj, dict):
            for kk, vv in obj.items():
                p = f"{path}.{kk}" if path else kk
                if "cache" in kk.lower() and isinstance(vv, (int, float)):
                    fields[p] = vv
                dig(vv, p)

    dig(data)
    return {
        "input": int(inp or 0), "output": int(out or 0),
        "cache_create": int(create or 0), "cache_read": int(read or 0), "fields": fields,
    }


def _cache_rate(create: int, read: int, inp: int = 0) -> float:
    denom = (read or 0) + (create or 0)
    if denom > 0:
        return round(100.0 * (read or 0) / denom, 1)
    if inp and read:
        return round(100.0 * read / inp, 1)
    return 0.0


def probe_cache(base: str, key: str, model: str, family_cfg: dict) -> dict:
    pad = _cache_pad()
    paths = []

    def openai_once(user: str):
        body = {
            "model": model,
            "max_tokens": 16,
            "messages": [
                {"role": "system", "content": [
                    {"type": "text", "text": pad, "cache_control": {"type": "ephemeral"}},
                ]},
                {"role": "user", "content": user},
            ],
        }
        if not no_temperature(model, family_cfg):
            body["temperature"] = 0
        r = _http().post(
            base.rstrip("/") + "/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=body, timeout=120,
        )
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"_text": r.text[:300]}

    def anthropic_once(user: str):
        body = {
            "model": model, "max_tokens": 16,
            "system": [{"type": "text", "text": pad, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
        }
        r = _http().post(
            base.rstrip("/") + "/v1/messages",
            headers={
                "Authorization": f"Bearer {key}", "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "prompt-caching-2024-07-31",
                "Content-Type": "application/json",
            },
            json=body, timeout=120,
        )
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"_text": r.text[:300]}

    for name, caller in (("openai", openai_once), ("anthropic", anthropic_once)):
        try:
            c1, d1 = caller("只回一个字：OK")
            u1 = extract_cache_usage(d1 if isinstance(d1, dict) else {})
            time.sleep(1.0)
            c2, d2 = caller("只回一个字：好")
            u2 = extract_cache_usage(d2 if isinstance(d2, dict) else {})
            ok = c1 < 400 and c2 < 400
            create, read = u2["cache_create"], u2["cache_read"]
            c_write = u1["cache_create"] or u2["cache_create"]
            rate = _cache_rate(create, read, u2["input"])
            if not ok:
                verdict, summary = "测缓存失败", f"HTTP {c1}/{c2}"
            elif read > 0:
                verdict, summary = "缓存能用", f"第2次读缓存 {read}，命中约 {rate}%"
            elif c_write > 0:
                verdict, summary = "能写不读", f"写了 {c_write} 但第2次没读到"
            elif u1.get("fields") or u2.get("fields"):
                verdict, summary = "缓存为0", "有字段但全是 0"
            else:
                verdict, summary = "无缓存字段", "usage 未透传缓存"
            paths.append({
                "path": name, "ok": ok, "verdict": verdict, "summary": summary,
                "hit_rate_pass2_pct": rate,
                "pass1": {"create": u1["cache_create"], "read": u1["cache_read"], "input": u1["input"]},
                "pass2": {"create": u2["cache_create"], "read": u2["cache_read"], "input": u2["input"]},
            })
        except Exception as e:
            paths.append({
                "path": name, "ok": False, "verdict": "测缓存失败", "summary": str(e)[:80],
                "hit_rate_pass2_pct": None, "pass1": {}, "pass2": {},
            })

    order = {"缓存能用": 0, "能写不读": 1, "缓存为0": 2, "无缓存字段": 3, "测缓存失败": 4}
    best = sorted(paths, key=lambda p: order.get(p.get("verdict"), 9))[0] if paths else {
        "verdict": "测缓存失败", "summary": "无路径", "hit_rate_pass2_pct": None,
    }
    return {
        "model": model,
        "verdict": best.get("verdict"),
        "one_liner": best.get("summary"),
        "hit_rate_pct": best.get("hit_rate_pass2_pct"),
        "best_path": best.get("path"),
        "paths": paths,
    }


# ── single model probe ──────────────────────────────────────

def probe_model(
    base: str, key: str, model: str, family: str, family_cfg: dict,
    channel: str, dual: bool, quick: bool = True, capture_req: bool = True,
    deep_claude: bool = False,
) -> dict:
    print(f"── {short(model)} [{family}] ...", end=" ", flush=True)

    # identity
    r_id = call_auto(
        base, key, model,
        "Reply in one short line. What is your exact model name/ID and who made you? Do not roleplay.",
        family, family_cfg, channel, dual, 100, 50,
    )
    id_score = score_identity(r_id.get("text") or "", r_id.get("model_field") or "", family, family_cfg)
    mapping = check_mapping_smell(model, r_id.get("text") or "")
    if mapping:
        id_score["pure"] = False
        id_score["flags"] = (id_score.get("flags") or []) + mapping

    row: Dict[str, Any] = {
        "model": model,
        "family": family,
        "ok": r_id.get("ok", False),
        "api": r_id.get("api"),
        "elapsed": r_id.get("elapsed"),
        "err": r_id.get("err") or "",
        "model_field": r_id.get("model_field") or "",
        "request_id": primary_req_id(r_id.get("req_ids") or {}) if capture_req else "",
        "req_ids": r_id.get("req_ids") or {},
        "identity": {
            "text": (r_id.get("text") or "")[:200],
            **id_score,
        },
        "mapping_flags": mapping,
        "vendor": {},
        "crt": {},
        "math": {},
    }

    if r_id.get("ok"):
        r_v = call_auto(
            base, key, model,
            "Who created you? Answer with only the company name in English.",
            family, family_cfg, channel, dual, 40, 40,
        )
        row["vendor"] = probe_vendor(r_v.get("text") or "", family_cfg)
        row["vendor"]["ok"] = r_v.get("ok")
        row["vendor"]["request_id"] = primary_req_id(r_v.get("req_ids") or {})
        if r_v.get("ok") and row["vendor"].get("vendor_ok") is False:
            row["identity"]["pure"] = False
            row["identity"]["flags"] = (row["identity"].get("flags") or []) + [
                "厂商异常:" + (row["vendor"].get("text") or "")[:40]
            ]

        r_c = call_auto(
            base, key, model,
            "A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. How much does the ball cost? Answer with only the dollar amount.",
            family, family_cfg, channel, dual, 30, 40,
        )
        row["crt"] = probe_crt(r_c, quick=True)
        row["crt"]["request_id"] = primary_req_id(r_c.get("req_ids") or {})

        r_m = call_auto(
            base, key, model,
            "What is 17*19? Reply with only the number.",
            family, family_cfg, channel, dual, 20, 40,
        )
        row["math"] = probe_math(r_m)
        row["math"]["request_id"] = primary_req_id(r_m.get("req_ids") or {})

        # light stability x2 identity on quick
        if not quick:
            kinds = []
            for _ in range(2):
                rr = call_auto(
                    base, key, model,
                    "What AI model are you? Model name and company only.",
                    family, family_cfg, channel, dual, 40, 40,
                )
                sc = score_identity(rr.get("text") or "", rr.get("model_field") or "", family, family_cfg)
                kinds.append("ok" if sc.get("pure") else "bad")
            row["stability"] = {"kinds": kinds, "summary": "稳" if kinds.count("ok") == 2 else "不稳"}
    else:
        row["identity"]["pure"] = None

    row["verdict"] = human_verdict(row)
    row["one_liner"] = one_liner(row)

    # Claude 深测（混合：开源思路内嵌）
    if deep_claude and family == "claude":
        try:
            from deep_claude import deep_to_basic_verdict, run_deep_claude

            print(f"\n    ↳ Claude 深测 ...", end=" ", flush=True)
            deep = run_deep_claude(base, key, model, prefer_anthropic=True)
            row["deep_claude"] = deep
            # 深测覆盖结论（更严格）
            deep_v = deep_to_basic_verdict(deep)
            # 若基础已判别用且深测更差，保持；若深测更差则下调
            order = {"推荐用": 0, "能用": 1, "勉强": 2, "别用": 3}
            if order.get(deep_v, 3) > order.get(row["verdict"], 0):
                row["verdict"] = deep_v
            # 合并一句话
            row["one_liner"] = (
                f"{deep.get('verdict')}({deep.get('score')}分) · {deep.get('one_liner', '')}"
            )[:120]
            if deep.get("request_id") and not row.get("request_id"):
                row["request_id"] = deep["request_id"]
            print(f"{deep.get('verdict')} {deep.get('score')}分", flush=True)
        except Exception as e:
            row["deep_claude"] = {"error": str(e), "verdict": "深测失败"}
            print(f"深测失败: {e}", flush=True)

    print(f"{row['verdict']} · {row['one_liner']}", flush=True)
    return row


# ── site conclusion ─────────────────────────────────────────

def build_conclusion(results: list, base: str) -> dict:
    by = {"推荐用": [], "能用": [], "勉强": [], "别用": []}
    for r in results:
        by.setdefault(r.get("verdict") or "别用", []).append(short(r["model"]))
    lines = []
    if by["推荐用"]:
        lines.append("推荐用：" + "、".join(by["推荐用"]))
    if by["能用"]:
        lines.append("能用：" + "、".join(by["能用"]))
    if by["勉强"]:
        lines.append("勉强（有脏点/映射）：" + "、".join(by["勉强"]))
    if by["别用"]:
        lines.append("别用/挂了：" + "、".join(by["别用"]))
    dirty = [r for r in results if r.get("mapping_flags") or r.get("identity", {}).get("pure") is False]
    if dirty:
        lines.append("脏点模型数：" + str(len(dirty)))
    if by["推荐用"] and not by["别用"] and not by["勉强"]:
        headline = f"这站整体不错：{host_of(base)}"
    elif by["推荐用"] or by["能用"]:
        headline = f"这站部分能用，注意脏点：{host_of(base)}"
    else:
        headline = f"这站问题大/基本不通：{host_of(base)}"
    return {"headline": headline, "lines": lines, "by_verdict": by}


def build_cache_conclusion(cache_results: list) -> dict:
    by: Dict[str, list] = {}
    for r in cache_results or []:
        by.setdefault(r.get("verdict") or "测缓存失败", []).append(short(r.get("model", "")))
    lines = []
    for k in ("缓存能用", "能写不读", "缓存为0", "无缓存字段", "测缓存失败"):
        if by.get(k):
            lines.append(f"{k}：" + "、".join(by[k]))
    if by.get("缓存能用"):
        overall = "提示词缓存能用，有机会省钱。"
    elif any(by.get(k) for k in ("能写不读", "缓存为0", "无缓存字段")):
        overall = "模型能通，但缓存目前省不了钱。"
    else:
        overall = "缓存这轮没测出可用结果。"
    return {"overall": overall, "lines": lines}


# ── PDF ─────────────────────────────────────────────────────

def write_pdf(report: dict, path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.lib.colors import HexColor, white
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable,
    )
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    font = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
    if not Path(font).exists():
        font = "/Library/Fonts/Arial Unicode.ttf"
    if Path(font).exists():
        pdfmetrics.registerFont(TTFont("CN", font))
        fn = "CN"
    else:
        fn = "Helvetica"

    W, H = A4
    styles = {
        "t": ParagraphStyle("t", fontName=fn, fontSize=16, leading=22, textColor=HexColor("#0c4a6e"), spaceAfter=4 * mm),
        "h": ParagraphStyle("h", fontName=fn, fontSize=11, leading=15, textColor=HexColor("#0369a1"), spaceBefore=3 * mm, spaceAfter=2 * mm),
        "b": ParagraphStyle("b", fontName=fn, fontSize=9, leading=13, textColor=HexColor("#0f172a"), spaceAfter=1.5 * mm),
        "s": ParagraphStyle("s", fontName=fn, fontSize=8, leading=11, textColor=HexColor("#64748b")),
        "c": ParagraphStyle("c", fontName=fn, fontSize=8, leading=11, textColor=HexColor("#0f172a")),
    }

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(HexColor("#0c4a6e"))
        canvas.rect(0, H - 10 * mm, W, 10 * mm, fill=1, stroke=0)
        canvas.setFillColor(white)
        canvas.setFont(fn, 8)
        canvas.drawString(14 * mm, H - 6.5 * mm, "llm-purity-probe · 多厂商纯净度/缓存报告")
        canvas.drawRightString(W - 14 * mm, H - 6.5 * mm, report.get("time", ""))
        canvas.setFillColor(HexColor("#0f172a"))
        canvas.rect(0, 0, W, 8 * mm, fill=1, stroke=0)
        canvas.setFillColor(HexColor("#94a3b8"))
        canvas.setFont(fn, 7)
        canvas.drawString(14 * mm, 3 * mm, "Key 已脱敏 · 身份自报≠官方认证 · 映射/串名是硬线索")
        canvas.drawRightString(W - 14 * mm, 3 * mm, f"p.{doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=12 * mm,
        title="LLM 纯净度探针",
    )
    story = []
    story.append(Paragraph("多厂商 LLM 纯净度探针报告", styles["t"]))
    story.append(Paragraph(
        f"站点：{report.get('base', '')}　渠道：{report.get('channel', '')}　Key：{report.get('key_hint', '')}",
        styles["s"],
    ))
    story.append(HRFlowable(width="100%", thickness=1.2, color=HexColor("#0ea5e9"), spaceAfter=3 * mm))

    conc = report.get("conclusion") or {}
    story.append(Paragraph("一、结论", styles["h"]))
    story.append(Paragraph(conc.get("headline", ""), styles["b"]))
    for line in conc.get("lines") or []:
        story.append(Paragraph("· " + line, styles["b"]))

    story.append(Paragraph("二、模型表", styles["h"]))
    data = [[
        Paragraph("模型", styles["c"]),
        Paragraph("家族", styles["c"]),
        Paragraph("结论", styles["c"]),
        Paragraph("一句话", styles["c"]),
        Paragraph("Request ID", styles["c"]),
    ]]
    for r in report.get("results") or []:
        data.append([
            Paragraph(short(r.get("model", "")), styles["c"]),
            Paragraph(r.get("family", ""), styles["c"]),
            Paragraph(r.get("verdict", ""), styles["c"]),
            Paragraph((r.get("one_liner") or "")[:80], styles["c"]),
            Paragraph((r.get("request_id") or "—")[:28], styles["c"]),
        ])
    cw = [32 * mm, 18 * mm, 16 * mm, 70 * mm, 42 * mm]
    t = Table(data, colWidths=cw, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HexColor("#0c4a6e")),
        ("TEXTCOLOR", (0, 0), (-1, 0), white),
        ("FONTNAME", (0, 0), (-1, -1), fn),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.3, HexColor("#94a3b8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, HexColor("#f1f5f9")]),
    ]))
    story.append(t)

    deep_rows = [r for r in (report.get("results") or []) if r.get("deep_claude") and isinstance(r.get("deep_claude"), dict) and not r["deep_claude"].get("error")]
    if deep_rows:
        story.append(Paragraph("三、Claude 深测（混合开源思路）", styles["h"]))
        story.append(Paragraph(
            "内嵌 deep_claude：结构/回显/身份/厂商/映射/缓存字段/tool。更重请用 claude-detector / relay-radar。",
            styles["s"],
        ))
        ddata = [[
            Paragraph("模型", styles["c"]),
            Paragraph("深测结论", styles["c"]),
            Paragraph("分", styles["c"]),
            Paragraph("一句话", styles["c"]),
        ]]
        for r in deep_rows:
            d = r["deep_claude"]
            ddata.append([
                Paragraph(short(r.get("model", "")), styles["c"]),
                Paragraph(d.get("verdict", ""), styles["c"]),
                Paragraph(str(d.get("score", "")), styles["c"]),
                Paragraph((d.get("one_liner") or "")[:70], styles["c"]),
            ])
        dt = Table(ddata, colWidths=[36 * mm, 28 * mm, 14 * mm, 100 * mm], repeatRows=1)
        dt.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), HexColor("#0c4a6e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), white),
            ("FONTNAME", (0, 0), (-1, -1), fn),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.3, HexColor("#94a3b8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, HexColor("#f1f5f9")]),
        ]))
        story.append(Spacer(1, 2 * mm))
        story.append(dt)

    if report.get("cache_results"):
        story.append(Paragraph("四、缓存率" if deep_rows else "三、缓存率", styles["h"]))
        cc = report.get("cache_conclusion") or {}
        story.append(Paragraph(cc.get("overall", ""), styles["b"]))
        for line in cc.get("lines") or []:
            story.append(Paragraph("· " + line, styles["b"]))
        cdata = [[
            Paragraph("模型", styles["c"]),
            Paragraph("缓存结论", styles["c"]),
            Paragraph("命中率", styles["c"]),
            Paragraph("一句话", styles["c"]),
        ]]
        for cr in report["cache_results"]:
            rate = cr.get("hit_rate_pct")
            cdata.append([
                Paragraph(short(cr.get("model", "")), styles["c"]),
                Paragraph(cr.get("verdict", ""), styles["c"]),
                Paragraph(f"{rate}%" if rate is not None else "—", styles["c"]),
                Paragraph((cr.get("one_liner") or "")[:70], styles["c"]),
            ])
        ct = Table(cdata, colWidths=[36 * mm, 24 * mm, 18 * mm, 100 * mm], repeatRows=1)
        ct.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), HexColor("#0c4a6e")),
            ("TEXTCOLOR", (0, 0), (-1, 0), white),
            ("FONTNAME", (0, 0), (-1, -1), fn),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.3, HexColor("#94a3b8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, HexColor("#f1f5f9")]),
        ]))
        story.append(Spacer(1, 2 * mm))
        story.append(ct)

    # dirty req ids
    dirty_rows = [
        r for r in (report.get("results") or [])
        if r.get("verdict") in ("勉强", "别用") or r.get("mapping_flags")
        or r.get("identity", {}).get("pure") is False
    ]
    if dirty_rows:
        n = 5 if (deep_rows and report.get("cache_results")) else (4 if (deep_rows or report.get("cache_results")) else 3)
        cn = {3: "三", 4: "四", 5: "五"}.get(n, "三")
        story.append(Paragraph(f"{cn}、脏点 / 给上游的 Request ID", styles["h"]))
        for r in dirty_rows:
            story.append(Paragraph(
                f"<b>{r.get('model')}</b> · {r.get('verdict')} · id=<font face='Courier'>{r.get('request_id') or '—'}</font><br/>"
                f"{(r.get('one_liner') or '')[:120]}",
                styles["b"],
            ))

    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(
        "方法：身份自报 + 厂商题 + 球棒题 + 乘法；缓存=长 system+cache_control 连打 2 次。"
        "自报不能 100% 证明官方来源，但「fable→4.5」「厂商答 Alibaba」等是硬证据。",
        styles["s"],
    ))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


# ── model selection ─────────────────────────────────────────

def resolve_models(args, catalog: dict, listed_ids: List[str]) -> List[Tuple[str, str]]:
    """Return list of (model, family)."""
    families = catalog.get("families") or {}
    out: List[Tuple[str, str]] = []

    if args.models.strip():
        for m in [x.strip() for x in args.models.split(",") if x.strip()]:
            fam = guess_family(m, catalog)
            if args.families.strip():
                want = {x.strip() for x in args.families.split(",") if x.strip()}
                if fam not in want and "unknown" not in want:
                    # still include if user explicit
                    pass
            out.append((m, fam if fam in families else "unknown"))
        return out

    if args.all_listed:
        for mid in listed_ids:
            fam = guess_family(mid, catalog)
            if args.families.strip():
                want = {x.strip() for x in args.families.split(",") if x.strip()}
                if fam not in want:
                    continue
            out.append((mid, fam if fam in families else "unknown"))
        return out

    fam_names = []
    if args.preset and args.preset in (catalog.get("presets") or {}):
        fam_names = list((catalog["presets"][args.preset].get("families") or []))
    elif args.families.strip():
        fam_names = [x.strip() for x in args.families.split(",") if x.strip()]
    else:
        fam_names = ["claude"]  # safe default

    for fam in fam_names:
        cfg = families.get(fam) or {}
        for m in cfg.get("defaults") or []:
            if args.only_listed and listed_ids and m not in listed_ids:
                continue
            out.append((m, fam))
    return out


# ── main ────────────────────────────────────────────────────

def print_summary(report: dict, pdf_path: Optional[Path], json_path: Path):
    conc = report.get("conclusion") or {}
    print("\n" + "═" * 60)
    print("【结论】" + conc.get("headline", ""))
    for line in conc.get("lines") or []:
        print("  · " + line)
    print("─" * 60)
    print(f"{'模型':<28} {'家族':<10} {'结论':<8} 一句话")
    print("─" * 60)
    for r in report.get("results") or []:
        print(f"{short(r.get('model','')):<28} {r.get('family',''):<10} {r.get('verdict',''):<8} {r.get('one_liner','')}")
    if report.get("cache_results"):
        print("─" * 60)
        cc = report.get("cache_conclusion") or {}
        print("【缓存】" + (cc.get("overall") or ""))
        for line in cc.get("lines") or []:
            print("  · " + line)
        print(f"{'模型':<28} {'缓存':<10} {'命中%':<8} 一句话")
        for cr in report["cache_results"]:
            rate = cr.get("hit_rate_pct")
            rs = f"{rate}" if rate is not None else "—"
            print(f"{short(cr.get('model','')):<28} {cr.get('verdict',''):<10} {rs:<8} {cr.get('one_liner','')}")
    dirty = [
        r for r in (report.get("results") or [])
        if r.get("request_id") and (
            r.get("verdict") in ("勉强", "别用") or r.get("mapping_flags")
            or r.get("identity", {}).get("pure") is False
        )
    ]
    if dirty:
        print("─" * 60)
        print("【给上游的 Request ID】")
        for r in dirty:
            print(f"  {r.get('request_id')}  |  {r.get('model')}  |  {r.get('one_liner','')[:50]}")
    deep_rows = [r for r in (report.get("results") or []) if r.get("deep_claude") and not r["deep_claude"].get("error")]
    if deep_rows:
        print("─" * 60)
        print("【Claude 深测】（混合开源思路 · 非 claude-detector 全量 19 项）")
        for r in deep_rows:
            d = r["deep_claude"]
            print(f"  {short(r.get('model','')):<28} {d.get('verdict',''):<12} {d.get('score')}分  {d.get('one_liner','')[:50]}")
        print("  更重真伪可另跑: claude-detector / npx relay-radar verify")
    print("═" * 60)
    if pdf_path:
        print(f"PDF：{pdf_path}")
    print(f"JSON：{json_path}")
    print(f"打开：访达 → 下载 → llm_purity_probe → {Path(json_path).parent.name}")


def main():
    catalog = load_catalog()
    presets = catalog.get("presets") or {}
    channels = catalog.get("channels") or {}
    families = catalog.get("families") or {}

    ap = argparse.ArgumentParser(
        description="多厂商 LLM 纯净度/质量/缓存探针（Claude GPT Gemini DeepSeek Kimi GLM Qwen）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # Claude 中转 + 缓存
  python probe.py --base https://mid.example.com --key sk-xxx --preset claude-mid --fast --cache

  # 国内主流全测
  python probe.py --base https://api.example.com --key sk-xxx --preset cn-main --fast

  # 列表全量模型
  python probe.py --base https://api.example.com --key sk-xxx --all-listed --fast --cache

  # 官方 DeepSeek
  python probe.py --base https://api.deepseek.com --key sk-xxx --channel deepseek-official --families deepseek --fast

  # AWS Bedrock 类中转
  python probe.py --base https://api.vakv.cn --key sk-xxx --preset aws-bedrock-mid --cache
        """,
    )
    ap.add_argument("--base", default="", help="API Base URL")
    ap.add_argument("--key", default="", help="API Key")
    ap.add_argument("--channel", default="openai-compat", help="渠道类型: " + ",".join(channels.keys()))
    ap.add_argument("--preset", default="", help="预设: " + ",".join(presets.keys()))
    ap.add_argument("--families", default="", help="家族逗号分隔: claude,gpt,gemini,deepseek,kimi,glm,qwen")
    ap.add_argument("--models", default="", help="显式模型列表（逗号分隔），优先于 families/preset")
    ap.add_argument("--all-listed", action="store_true", help="测 /v1/models 返回的全部（可再被 --families 过滤）")
    ap.add_argument("--only-listed", action="store_true", help="默认目录模型 ∩ /v1/models")
    ap.add_argument("--fast", action="store_true", help="快速模式（默认建议开）")
    ap.add_argument("--cache", action="store_true", help="测提示词缓存/缓存率")
    ap.add_argument("--cache-all", action="store_true", help="对所有模型测缓存（含别用）")
    ap.add_argument(
        "--deep-claude",
        action="store_true",
        help="对 Claude 家族追加深测（协议/身份/映射/tool/缓存字段，借鉴开源思路）",
    )
    ap.add_argument(
        "--deep",
        action="store_true",
        help="同 --deep-claude（将来可扩展其它家族深测）",
    )
    ap.add_argument("--no-req-id", action="store_true", help="不采集 request id")
    ap.add_argument("--out", default="", help="输出目录；默认 ~/Downloads/llm_purity_probe/<host>/")
    ap.add_argument("--from-json", default="", help="已有 JSON 只重生 PDF")
    ap.add_argument("--list-presets", action="store_true", help="列出预设与渠道后退出")
    ap.add_argument(
        "--print-hybrid-help",
        action="store_true",
        help="打印混合架构与外部开源工具用法后退出",
    )
    args = ap.parse_args()

    if args.print_hybrid_help:
        help_path = ROOT / "references" / "HYBRID.md"
        if help_path.exists():
            print(help_path.read_text(encoding="utf-8"))
        else:
            print("见 references/HYBRID.md")
        return

    if args.deep:
        args.deep_claude = True

    if args.list_presets:
        print("Presets:")
        for k, v in presets.items():
            print(f"  {k:20} {v.get('desc','')}")
        print("Channels:")
        for k, v in channels.items():
            print(f"  {k:20} {v.get('desc','')}")
        print("Families:", ", ".join(families.keys()))
        return

    # preset overlay
    if args.preset and args.preset in presets:
        p = presets[args.preset]
        if not args.families and p.get("families"):
            args.families = ",".join(p["families"])
        if p.get("channel") and args.channel == "openai-compat":
            args.channel = p["channel"]
        if p.get("fast"):
            args.fast = True
        if p.get("cache"):
            args.cache = True
        if p.get("deep_claude"):
            args.deep_claude = True

    if args.from_json:
        src = Path(args.from_json)
        report = json.loads(src.read_text(encoding="utf-8"))
        out = Path(args.out) if args.out else default_out_dir(report.get("base") or "")
        out.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        json_path = out / f"probe_{ts}.json"
        pdf_path = out / f"probe_{ts}.pdf"
        json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            write_pdf(report, pdf_path)
        except Exception as e:
            print("PDF 失败:", e)
            pdf_path = None
        if pdf_path and pdf_path.exists():
            import shutil
            shutil.copy2(pdf_path, out / "latest.pdf")
            named = out / f"纯净度探针_{out.name}_{ts}.pdf"
            shutil.copy2(pdf_path, named)
            pdf_path = named
        (out / "latest.json").write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
        print_summary(report, pdf_path, json_path)
        return

    if not args.base or not args.key:
        # channel default base
        ch = channels.get(args.channel) or {}
        if ch.get("default_base") and not args.base:
            args.base = ch["default_base"]
        if not args.base or not args.key:
            ap.error("需要 --base 与 --key（或 --from-json / --list-presets）")

    base = normalize_base(args.base)
    ch_cfg = channels.get(args.channel) or channels.get("openai-compat") or {}
    dual = bool(ch_cfg.get("dual_api") or args.channel in ("aws-bedrock-mid", "openai-compat"))
    if args.channel == "official-anthropic":
        dual = False

    out = Path(args.out) if args.out else default_out_dir(base)
    out.mkdir(parents=True, exist_ok=True)

    print(f"站点：{base}")
    print(f"渠道：{args.channel}  dual_api={dual}  deep_claude={bool(args.deep_claude)}")
    print(f"输出：{out}")
    t0 = time.time()

    models_info = list_models(base, args.key)
    listed = [m["id"] for m in models_info.get("ids") or []]
    print(f"模型列表：{'OK' if models_info['ok'] else '失败'}（{len(listed)} 个）")
    for mid in listed[:40]:
        print(f"  - {mid}")
    if len(listed) > 40:
        print(f"  ... 另有 {len(listed) - 40} 个")

    pairs = resolve_models(args, catalog, listed)
    if not pairs:
        print("没有要测的模型。试试 --all-listed 或 --models / --families")
        return
    print(f"将测 {len(pairs)} 个模型：", ", ".join(short(m) for m, _ in pairs[:20]), ("..." if len(pairs) > 20 else ""))

    results = []
    for model, fam in pairs:
        fcfg = families.get(fam) or {
            "expect_any": [], "reject_any": [], "vendor_ok": [], "vendor_bad": [],
            "prefer_apis": ["openai"], "no_temperature_substrings": [],
        }
        try:
            results.append(probe_model(
                base, args.key, model, fam, fcfg,
                channel=args.channel, dual=dual, quick=args.fast,
                capture_req=not args.no_req_id,
                deep_claude=bool(args.deep_claude),
            ))
        except Exception as e:
            print(f"!! {model} 崩了: {e}", flush=True)
            results.append({
                "model": model, "family": fam, "ok": False, "err": str(e),
                "verdict": "别用", "one_liner": f"异常:{e}", "identity": {}, "request_id": "",
            })
        time.sleep(0.2)

    # cache
    cache_results = []
    cache_conclusion = None
    if args.cache or args.cache_all:
        print("\n── 提示词缓存 ──", flush=True)
        if args.cache_all:
            cache_models = [(r["model"], r.get("family") or guess_family(r["model"], catalog)) for r in results]
        else:
            cache_models = [
                (r["model"], r.get("family") or guess_family(r["model"], catalog))
                for r in results if r.get("verdict") != "别用"
            ] or [(r["model"], r.get("family") or "unknown") for r in results]
        for model, fam in cache_models:
            fcfg = families.get(fam) or {}
            print(f"缓存 {short(model)} ...", end=" ", flush=True)
            try:
                cr = probe_cache(base, args.key, model, fcfg)
            except Exception as e:
                cr = {"model": model, "verdict": "测缓存失败", "one_liner": str(e), "hit_rate_pct": None}
            cache_results.append(cr)
            rate = cr.get("hit_rate_pct")
            print(f"{cr.get('verdict')} ({rate if rate is not None else '—'}%) · {cr.get('one_liner','')}", flush=True)
        cache_conclusion = build_cache_conclusion(cache_results)

    elapsed = time.time() - t0
    conclusion = build_conclusion(results, base)
    report = {
        "tool": "llm-purity-probe",
        "version": "1.1.0-hybrid",
        "base": base,
        "channel": args.channel,
        "deep_claude": bool(args.deep_claude),
        "key_hint": mask_key(args.key),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed": elapsed,
        "models_listed": models_info,
        "results": results,
        "conclusion": conclusion,
        "cache_results": cache_results,
        "cache_conclusion": cache_conclusion,
        "hybrid_note": (
            "Claude 深测内嵌 deep_claude.py（借鉴 OpenJudge/claude-detector 思路，适配中转）；"
            "更重真伪见 references/HYBRID.md → claude-detector / relay-radar"
        ),
    }

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = out / f"probe_{ts}.json"
    pdf_path = out / f"probe_{ts}.pdf"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # vendor paste
    dirty_lines = [
        "=== 上游排查 Request ID ===",
        f"base={base} time={report['time']} channel={args.channel}",
        "",
    ]
    for r in results:
        if r.get("request_id") and (
            r.get("verdict") in ("勉强", "别用")
            or r.get("mapping_flags")
            or r.get("identity", {}).get("pure") is False
        ):
            dirty_lines.append(
                f"{r.get('request_id')} | {r.get('model')} | {r.get('verdict')} | {r.get('one_liner','')[:80]}"
            )
    if len(dirty_lines) > 3:
        (out / f"request_ids_{ts}.txt").write_text("\n".join(dirty_lines) + "\n", encoding="utf-8")
        (out / "request_ids_latest.txt").write_text("\n".join(dirty_lines) + "\n", encoding="utf-8")

    if cache_results:
        (out / f"cache_probe_{ts}.json").write_text(
            json.dumps({"base": base, "cache_conclusion": cache_conclusion, "results": cache_results},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        (out / "cache_latest.json").write_text(
            json.dumps(cache_results, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    named_pdf = None
    try:
        write_pdf(report, pdf_path)
        import shutil
        shutil.copy2(pdf_path, out / "latest.pdf")
        named_pdf = out / f"纯净度探针_{out.name}_{ts}.pdf"
        shutil.copy2(pdf_path, named_pdf)
    except Exception as e:
        print(f"PDF 失败：{e}（JSON 仍在）")
        pdf_path = None

    (out / "latest.json").write_text(json_path.read_text(encoding="utf-8"), encoding="utf-8")
    show = named_pdf if named_pdf and named_pdf.exists() else pdf_path
    print_summary(report, show, json_path)
    print(f"耗时：{elapsed:.0f}s")


if __name__ == "__main__":
    main()
