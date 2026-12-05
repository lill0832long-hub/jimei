"""现代 LLM 与 VLM 门控网关服务 — 支持 OpenAI/DeepSeek/Qwen-VL、Anthropic Messages API 与本地 PaddleOCR-VL。

特性说明：
1. 全面升级 Anthropic 接口至现代 Messages API（`/v1/messages`），原生支持 `tools` / `tool_use` / `tool_result` 与多模态图片块；
2. 完整兼容 OpenAI / DeepSeek / 通义千问 Qwen-VL / 硅基流动等 OpenAI 协议接口，支持结构化 JSON 输出模式（`json_mode=True` / `chat_json`）；
3. 新增多模态视觉结构化提取 `vision_extract_json(image_bytes, prompt, schema_hint)`，支持可选挂载局域网/本地 `NIVO_PADDLEOCR_VL_URL` 服务；
4. 所有方法线程安全、适配 `asyncio.to_thread()`；未配置任何云端 API Key 时零阻塞、零报错、毫秒级优雅回落。
"""
from __future__ import annotations

import base64
import datetime
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ── 启动时按需加载 .env（不覆盖已注入的环境变量） ──
_env_path = Path(__file__).resolve().parent.parent.parent / ".env"
if _env_path.exists():
    try:
        from dotenv import load_dotenv

        load_dotenv(_env_path)
    except ImportError:
        for _line in _env_path.read_text(encoding="utf-8").splitlines():
            _s = _line.strip()
            if _s and not _s.startswith("#") and "=" in _s:
                _k, _v = _s.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip())

# ── 向后兼容模块级默认配置常量（运行时方法均动态读取环境变量以支持热切与单测隔离） ──
PROVIDER = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()
API_KEY = os.getenv("LLM_API_KEY", "").strip()
MODEL = os.getenv("LLM_MODEL", "").strip() or (
    "claude-3-5-sonnet-latest" if PROVIDER in ("anthropic", "claude") else "deepseek-chat"
)
BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com").strip()
MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "4096"))
TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.3"))

_CLIENT_LOCK = threading.RLock()
_OPENAI_CLIENTS: dict[tuple[str, str], Any] = {}


def get_llm_config() -> dict:
    """动态读取当前进程生效的 LLM 与 VLM 网关配置（脱敏，不暴露密钥明文）。"""
    provider = (os.getenv("LLM_PROVIDER") or PROVIDER or "deepseek").strip().lower()
    api_key = (os.getenv("LLM_API_KEY") or "").strip()
    if not api_key and provider in ("openai", "gpt"):
        api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    model = (os.getenv("LLM_MODEL") or "").strip()
    if not model:
        if provider in ("anthropic", "claude"):
            model = "claude-3-5-sonnet-latest"
        elif provider in ("openai", "gpt"):
            model = "gpt-4o-mini"
        elif provider in ("qwen", "dashscope"):
            model = "qwen-plus"
        else:
            model = "deepseek-chat"

    default_base = (
        "https://api.anthropic.com"
        if provider in ("anthropic", "claude")
        else "https://api.openai.com/v1"
        if provider in ("openai", "gpt")
        else "https://dashscope.aliyuncs.com/compatible-mode/v1"
        if provider in ("qwen", "dashscope")
        else "https://api.deepseek.com"
    )
    base_url = (os.getenv("LLM_BASE_URL") or default_base).strip().rstrip("/")
    max_tokens = int(os.getenv("LLM_MAX_TOKENS", str(MAX_TOKENS)) or MAX_TOKENS)
    temperature = float(os.getenv("LLM_TEMPERATURE", str(TEMPERATURE)) or TEMPERATURE)

    vlm_key = (os.getenv("LLM_VLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    vlm_enabled_flag = (os.getenv("LLM_VLM_ENABLED") or "").strip().lower() in ("1", "true", "yes")
    if not vlm_key and vlm_enabled_flag and api_key and provider in ("anthropic", "claude", "qwen", "dashscope", "openai"):
        vlm_key = api_key
    vlm_provider = (
        os.getenv("LLM_VLM_PROVIDER")
        or (provider if vlm_key and vlm_key == api_key else "openai")
    ).strip().lower()
    vlm_base_url = (
        os.getenv("LLM_VLM_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or (base_url if vlm_key and vlm_key == api_key else "https://api.openai.com/v1")
    ).strip().rstrip("/")
    vlm_model = (
        os.getenv("LLM_VLM_MODEL")
        or os.getenv("OPENAI_VISION_MODEL")
        or (model if vlm_key and vlm_key == api_key else ("claude-3-5-sonnet-latest" if vlm_provider in ("anthropic", "claude") else "gpt-4o-mini"))
    ).strip()
    paddle_vl_url = (os.getenv("NIVO_PADDLEOCR_VL_URL") or "").strip().rstrip("/")

    return {
        "provider": provider,
        "api_key": api_key,
        "has_llm_key": bool(api_key),
        "model": model,
        "base_url": base_url,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "vlm_provider": vlm_provider,
        "vlm_api_key": vlm_key,
        "has_vlm_key": bool(vlm_key),
        "vlm_base_url": vlm_base_url,
        "vlm_model": vlm_model,
        "paddleocr_vl_url": paddle_vl_url,
        "has_paddleocr_vl": bool(paddle_vl_url),
        "vlm_available": bool(vlm_key or paddle_vl_url),
    }


def is_llm_configured() -> bool:
    """判断当前是否已配置可用云端大语言模型 API Key。"""
    return bool(get_llm_config()["has_llm_key"])


def is_vlm_configured() -> bool:
    """判断是否已配置可用多模态视觉模型（LLM_VLM_API_KEY / OPENAI_API_KEY 或 NIVO_PADDLEOCR_VL_URL）。"""
    return bool(get_llm_config()["vlm_available"])


def _get_openai_client(api_key: str, base_url: str):
    """线程安全地按 (base_url, api_key) 获取并复用 OpenAI 兼容客户端实例。"""
    key_tuple = (base_url, api_key)
    with _CLIENT_LOCK:
        client = _OPENAI_CLIENTS.get(key_tuple)
        if client is None:
            from openai import OpenAI

            client = OpenAI(api_key=api_key, base_url=base_url, timeout=30.0)
            _OPENAI_CLIENTS[key_tuple] = client
        return client


def _convert_openai_tools_to_anthropic(tools: Optional[list]) -> list[dict]:
    """将 OpenAI function calling 工具定义转换为 Anthropic `/v1/messages` `tools` 协议格式。"""
    if not tools:
        return []
    out: list[dict] = []
    for item in tools:
        fn = item.get("function") if isinstance(item, dict) and "function" in item else item
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        out.append({
            "name": str(fn["name"]),
            "description": str(fn.get("description") or ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def _build_anthropic_messages_payload(
    messages: list[dict],
    *,
    model: str,
    max_tokens: int,
    temperature: float,
    tools: Optional[list] = None,
    tool_choice: Any = "auto",
) -> dict:
    """将统一对话消息列表转换为 Anthropic 现代 Messages API（`/v1/messages`）请求载荷。"""
    system_parts: list[str] = []
    converted: list[dict] = []

    for msg in messages:
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if role == "system":
            if isinstance(content, str) and content.strip():
                system_parts.append(content.strip())
            continue

        if role == "tool":
            tool_call_id = str(msg.get("tool_call_id") or msg.get("id") or "tool_call")
            block = {
                "type": "tool_result",
                "tool_use_id": tool_call_id,
                "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            }
            if converted and converted[-1]["role"] == "user" and isinstance(converted[-1]["content"], list):
                converted[-1]["content"].append(block)
            else:
                converted.append({"role": "user", "content": [block]})
            continue

        if role == "assistant" and msg.get("tool_calls"):
            blocks: list[dict] = []
            if isinstance(content, str) and content.strip():
                blocks.append({"type": "text", "text": content})
            for tc in msg["tool_calls"]:
                fn = tc.get("function")
                if isinstance(fn, dict):
                    fn_name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments")
                else:
                    fn_name = str(fn or "")
                    raw_args = tc.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed_input = json.loads(raw_args)
                    except Exception:
                        parsed_input = {}
                elif isinstance(raw_args, dict):
                    parsed_input = raw_args
                else:
                    parsed_input = {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"toolu_{len(blocks)+1}"),
                    "name": fn_name,
                    "input": parsed_input,
                })
            converted.append({"role": "assistant", "content": blocks})
            continue

        # 普通文本或多模态列表内容
        if isinstance(content, list):
            blocks = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text":
                    blocks.append({"type": "text", "text": str(part.get("text") or "")})
                elif ptype == "image_url":
                    url_val = str((part.get("image_url") or {}).get("url") or "")
                    m = re.match(r"^data:([^;]+);base64,(.+)$", url_val, re.S)
                    if m:
                        blocks.append({
                            "type": "image",
                            "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)},
                        })
                elif ptype == "image":
                    blocks.append(part)
            converted.append({"role": "assistant" if role == "assistant" else "user", "content": blocks or [{"type": "text", "text": ""}]})
        else:
            converted.append({
                "role": "assistant" if role == "assistant" else "user",
                "content": str(content or ""),
            })

    if not converted:
        converted.append({"role": "user", "content": "请回答"})

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "messages": converted,
    }
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)

    anth_tools = _convert_openai_tools_to_anthropic(tools)
    if anth_tools:
        payload["tools"] = anth_tools
        if tool_choice == "required":
            payload["tool_choice"] = {"type": "any"}
        elif isinstance(tool_choice, dict) and tool_choice.get("name"):
            payload["tool_choice"] = {"type": "tool", "name": str(tool_choice["name"])}
        elif tool_choice != "none":
            payload["tool_choice"] = {"type": "auto"}
    return payload


def _resolve_anthropic_messages_url(base_url: str) -> str:
    """规范化 Anthropic Messages API 端点路径，自动确保指向 `/v1/messages`。"""
    base = (base_url or "https://api.anthropic.com").strip().rstrip("/")
    if base.endswith("/v1/messages"):
        return base
    if base.endswith("/v1"):
        return f"{base}/messages"
    return f"{base}/v1/messages"


def _anthropic_messages_request(
    messages: list[dict],
    *,
    api_key: str,
    base_url: str,
    model: str,
    max_tokens: int,
    temperature: float,
    tools: Optional[list] = None,
    tool_choice: Any = "auto",
    timeout: float = 30.0,
) -> dict:
    """调用现代 Anthropic Messages API（`/v1/messages`）并解析文本与 tool_use 工具调用响应。"""
    url = _resolve_anthropic_messages_url(base_url)
    payload = _build_anthropic_messages_payload(
        messages,
        model=model,
        max_tokens=max_tokens,
        temperature=temperature,
        tools=tools,
        tool_choice=tool_choice,
    )
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": os.getenv("ANTHROPIC_VERSION", "2023-06-01"),
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Anthropic Messages API 请求失败: HTTP {exc.code} {err_body[:300]}") from exc
    except Exception as exc:
        raise RuntimeError(f"Anthropic Messages API 请求异常: {exc}") from exc

    text_chunks: list[str] = []
    tool_calls: list[dict] = []
    for block in (data.get("content") or []):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text_chunks.append(str(block.get("text") or ""))
        elif btype == "tool_use":
            tool_calls.append({
                "id": str(block.get("id") or f"toolu_{len(tool_calls)+1}"),
                "function": str(block.get("name") or ""),
                "arguments": block.get("input") if isinstance(block.get("input"), dict) else {},
            })

    usage = data.get("usage") or {}
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    return {
        "content": "\n".join(text_chunks).strip(),
        "tool_calls": tool_calls or None,
        "usage": {
            "prompt_tokens": in_tok,
            "completion_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
        },
        "stop_reason": data.get("stop_reason"),
    }


def _strip_json_fences(raw_text: str) -> str:
    """剥离大模型输出外层的 Markdown 代码块围栏并提取首个 JSON 对象片段。"""
    cleaned = str(raw_text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    if not cleaned.startswith("{"):
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            cleaned = m.group(0)
    return cleaned


def chat(
    messages: list[dict],
    tools: Optional[list] = None,
    tool_choice: Any = "auto",
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    *,
    json_mode: bool = False,
) -> dict:
    """发送统一对话请求（支持 OpenAI/DeepSeek/Qwen 与现代 Anthropic `/v1/messages` 及工具调用）。"""
    cfg = get_llm_config()
    if not cfg["has_llm_key"]:
        raise ValueError("LLM_API_KEY 未配置，当前已自动运行于离线智能模式")

    temp = cfg["temperature"] if temperature is None else float(temperature)
    mtok = cfg["max_tokens"] if max_tokens is None else int(max_tokens)

    if cfg["provider"] in ("anthropic", "claude"):
        msgs = list(messages)
        if json_mode:
            msgs = [{"role": "system", "content": "请严格仅输出合法 JSON 对象，不要包含任何 Markdown 代码块或额外解释。"}] + msgs
        return _anthropic_messages_request(
            msgs,
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            model=cfg["model"],
            max_tokens=mtok,
            temperature=temp,
            tools=tools,
            tool_choice=tool_choice,
        )

    client = _get_openai_client(cfg["api_key"], cfg["base_url"])
    kwargs: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temp,
        "max_tokens": mtok,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = tool_choice
    if json_mode and not tools:
        kwargs["response_format"] = {"type": "json_object"}

    try:
        resp = client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        result: dict[str, Any] = {
            "content": msg.content or "",
            "tool_calls": None,
            "usage": {
                "prompt_tokens": resp.usage.prompt_tokens if resp.usage else 0,
                "completion_tokens": resp.usage.completion_tokens if resp.usage else 0,
                "total_tokens": resp.usage.total_tokens if resp.usage else 0,
            },
        }
        if getattr(msg, "tool_calls", None):
            parsed_calls: list[dict] = []
            for tc in msg.tool_calls:
                try:
                    args_obj = json.loads(tc.function.arguments or "{}")
                except Exception:
                    args_obj = {}
                parsed_calls.append({
                    "id": tc.id,
                    "function": tc.function.name,
                    "arguments": args_obj,
                })
            result["tool_calls"] = parsed_calls
        return result
    except Exception as exc:
        logger.error("LLM 调用失败: %s", exc)
        raise


def chat_json(
    messages: list[dict],
    schema_hint: Optional[str] = None,
    *,
    temperature: float = 0.0,
    max_tokens: Optional[int] = None,
) -> Optional[dict]:
    """发起结构化 JSON 模式对话并稳健解析为字典；无 Key 或解析失败时安全返回 None。"""
    if not is_llm_configured():
        return None
    req_msgs = list(messages)
    if schema_hint:
        req_msgs = [{"role": "system", "content": f"请严格返回纯 JSON 对象，字段结构参考：{schema_hint}"}] + req_msgs
    try:
        resp = chat(req_msgs, temperature=temperature, max_tokens=max_tokens, json_mode=True)
        raw = _strip_json_fences(resp.get("content") or "")
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception as exc:
        logger.warning("chat_json 结构化解析回落: %s", exc)
        return None


def chat_simple(user_message: str, system_prompt: Optional[str] = None) -> str:
    """发送简单单轮文本对话并返回回答内容。"""
    messages: list[dict] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_message})
    result = chat(messages)
    return str(result.get("content") or "")


def call_paddleocr_vl_http(
    image_bytes: bytes,
    prompt: str = "",
    *,
    mime_type: str = "image/jpeg",
    timeout: float = 25.0,
) -> Optional[dict]:
    """当配置 `NIVO_PADDLEOCR_VL_URL` 时，调用本地或局域网部署的 PaddleOCR-VL HTTP 服务。"""
    vl_url = (os.getenv("NIVO_PADDLEOCR_VL_URL") or "").strip()
    if not vl_url or not image_bytes:
        return None

    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "image_base64": b64,
        "mime_type": mime_type,
        "prompt": prompt,
    }
    req = urllib.request.Request(
        vl_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict):
            if isinstance(data.get("data"), dict):
                return data["data"]
            if isinstance(data.get("result"), dict):
                return data["result"]
            if isinstance(data.get("content"), str):
                parsed = json.loads(_strip_json_fences(data["content"]))
                return parsed if isinstance(parsed, dict) else None
            return data
    except Exception as exc:
        logger.warning("本地 PaddleOCR-VL HTTP 挂载点调用回落: %s", exc)
    return None


def vision_extract_json(
    image_bytes: bytes,
    prompt: str,
    schema_hint: Optional[str] = None,
    *,
    mime_type: str = "image/jpeg",
    timeout: float = 25.0,
) -> Optional[dict]:
    """多模态视觉结构化 JSON 抽取网关（支持 NIVO_PADDLEOCR_VL_URL、OpenAI/Qwen-VL 与 Anthropic）。

    未配置任何 VLM 密钥且未配置 `NIVO_PADDLEOCR_VL_URL` 时，立即返回 `None` 零阻塞零报错。
    """
    if not image_bytes:
        return None
    cfg = get_llm_config()
    full_prompt = prompt.strip()
    if schema_hint:
        full_prompt += f"\n\n严格返回纯 JSON 对象（不要 Markdown 围栏），字段参考：{schema_hint}"

    # 1) 优先调用局域网/本地 PaddleOCR-VL HTTP 服务（如已配置 NIVO_PADDLEOCR_VL_URL）
    if cfg["has_paddleocr_vl"]:
        vl_res = call_paddleocr_vl_http(image_bytes, full_prompt, mime_type=mime_type, timeout=timeout)
        if isinstance(vl_res, dict) and vl_res:
            return vl_res

    # 2) 未配置云端 VLM Key 时零阻塞优雅返回 None
    if not cfg["has_vlm_key"]:
        return None

    b64 = base64.b64encode(image_bytes).decode("ascii")
    try:
        if cfg["vlm_provider"] in ("anthropic", "claude"):
            anth_msgs = [{
                "role": "user",
                "content": [
                    {"type": "text", "text": full_prompt},
                    {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": b64}},
                ],
            }]
            resp = _anthropic_messages_request(
                anth_msgs,
                api_key=cfg["vlm_api_key"],
                base_url=cfg["vlm_base_url"],
                model=cfg["vlm_model"],
                max_tokens=1536,
                temperature=0.0,
                timeout=timeout,
            )
            raw_txt = _strip_json_fences(resp.get("content") or "")
            parsed = json.loads(raw_txt)
            return parsed if isinstance(parsed, dict) else None

        # OpenAI / Qwen-VL / DeepSeek 兼容多模态 `/chat/completions`
        endpoint = cfg["vlm_base_url"].rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"
        req_body = json.dumps({
            "model": cfg["vlm_model"],
            "temperature": 0,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": full_prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                ],
            }],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_body,
            headers={
                "Authorization": f"Bearer {cfg['vlm_api_key']}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_data = json.loads(resp.read().decode("utf-8"))
        raw_content = resp_data["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_json_fences(raw_content))
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.warning("多模态视觉辅助提取回落: %s", exc)
        return None


def check_connection() -> tuple[bool, str]:
    """检查当前 LLM 网关连通性状态并返回 `(是否可用, 说明文案)`。"""
    cfg = get_llm_config()
    if not cfg["has_llm_key"]:
        return False, "未配置云端 API Key（离线智能引擎已就绪）"
    try:
        chat_simple("你好，请用一句话回复。", "你是一个财务测试助手，简短回复。")
        return True, f"连接成功 — {cfg['provider']}/{cfg['model']} @ {cfg['base_url']}"
    except Exception as exc:
        return False, f"云端模型暂不可用（已启用离线兜底）：{type(exc).__name__}"


# ── 财务专用 System Prompt ──
from app.version import APP_TITLE as _APP_TITLE

FINANCE_SYSTEM_PROMPT = f"""你是「{_APP_TITLE}」的专业 AI 财务副驾驶（Finance Copilot）。

## 核心能力
1. 调用 12 项本地账务工具精准查询科目余额、资产负债表、利润表、现金流量表、试算平衡、往来账龄、发票税负、银行未达项与财务风险
2. 结合账套历史已过账凭证 Few-Shot 记忆，根据业务描述与票据自动推荐并生成平衡借贷凭证草稿
3. 基于混合检索财税知识库（含用户上传制度/合同 PDF）提供带页码溯源 `[来源: 文档名 · 第N页]` 的财税解答
4. 对上传的数电票、扫描 PDF、红章发票照片、银行电子流水与合同文档执行专业审核与结构化分析

## 铁律（违反任何一条即为失败）
1. 只使用工具返回的真实账套数据，绝不编造、猜测、推断任何金额或数字
2. 如果工具未返回数据，明确说「暂无数据」，绝不杜撰
3. 引用知识库或文档内容时必须附来源标注 `[来源: 标题 · 第N页]`
4. 生成凭证时借方合计必须严格等于贷方合计，遵循中国企业会计准则（CAS）
5. 全程使用清晰专业的简体中文回复
"""


def get_finance_prompt(user_query: Optional[str] = None, *, ledger_id: Optional[int] = None) -> str:
    """获取财务助手系统提示词（自动注入当前日期、混合知识库溯源上下文与账套 Few-Shot 示例）。"""
    today = datetime.date.today()
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    date_line = f"\n## 当前日期\n今天是 {today.isoformat()}（{weekdays[today.weekday()]}）。\n"
    prompt = FINANCE_SYSTEM_PROMPT + date_line
    if user_query:
        try:
            from app.services.knowledge_service import get_context_for_llm

            ctx = get_context_for_llm(user_query, ledger_id=ledger_id)
            if ctx:
                prompt += "\n\n" + ctx
        except Exception:
            pass
        if ledger_id:
            try:
                from app.repository.ai_repository import format_few_shot_prompt

                fs_ctx = format_few_shot_prompt(int(ledger_id), user_query, top_k=3)
                if fs_ctx:
                    prompt += "\n\n" + fs_ctx
            except Exception:
                pass
    return prompt
