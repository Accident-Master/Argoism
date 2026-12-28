"""R4-08: Isolated DeepSeek API adapter boundary & offline contract verification.

STRICTLY disabled by default (remote_enabled=False). Never sends network traffic just because
DEEPSEEK_API_KEY happens to exist in the environment. Never claims legacy V2 prices/models are
currently verified facts. Supports injectable transport for deterministic offline contract tests.
"""
import json
import os
from urllib.parse import urlsplit
import urllib.request
import urllib.error

from argoism.core import canonical, digest, now

DEFAULT_ENDPOINT = "https://api.deepseek.com/chat/completions"
ALLOWED_HOST = "api.deepseek.com"
ALLOWED_PATHS = ("/chat/completions", "/v1/chat/completions")


def read_config(*, allow_remote: bool = False, model_name: str | None = None, endpoint: str | None = None,
                max_cost_usd: float = 0.0, rate_table: dict | None = None):
    """Build explicit unverified provider config; remote calls stay blocked unless BOTH flags opt in."""
    env_enabled = (os.environ.get("ARGOISM_R4_REMOTE_LLM") == "1")
    url = endpoint or os.environ.get("ARGOISM_R4_DS_URL") or DEFAULT_ENDPOINT
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != ALLOWED_HOST
        or parsed.path not in ALLOWED_PATHS
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("不受信的远程模型服务地址（仅允许官方 HTTPS 固定路径）")
    model = (model_name or os.environ.get("ARGOISM_R4_DS_MODEL") or "configured-deepseek-model").strip()
    has_key = bool(os.environ.get("DEEPSEEK_API_KEY"))
    return dict(
        provider="deepseek_compat",
        remote_enabled=bool(allow_remote and env_enabled),
        explicit_opt_in=bool(allow_remote),
        env_opt_in=env_enabled,
        api_key_present=has_key,
        model=model,
        endpoint=url,
        pricing_verified=False,
        pricing_note="远端模型价格与型号未在本轮联网核验，旧 V2 费率不得视为当前事实。",
        max_cost_usd=float(max_cost_usd or 0.0),
        rate_table=rate_table,  # Optional caller-supplied (unverified) {"prompt_per_1m": float, "completion_per_1m": float}
    )


def _default_transport(url: str, headers: dict, body_bytes: bytes, timeout_s: float):
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
    # Strict: no env proxies, no redirects beyond standard safe POST check
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout_s) as resp:
        return resp.status, json.loads(resp.read(1024 * 1024).decode("utf-8"))


def select_constrained_action(
    brief: dict,
    menu: dict[str, str],
    *,
    allow_remote: bool = False,
    api_key: str | None = None,
    model_name: str | None = None,
    endpoint: str | None = None,
    max_cost_usd: float = 0.0,
    rate_table: dict | None = None,
    timeout_s: float = 15.0,
    transport=None,
) -> dict:
    """Request ONE constrained menu selection from DeepSeek-compatible API using anonymous counts only.

    Always fails closed with structured status codes instead of throwing opaque errors or leaking secrets.
    """
    started = now()
    cfg = read_config(
        allow_remote=allow_remote, model_name=model_name, endpoint=endpoint,
        max_cost_usd=max_cost_usd, rate_table=rate_table,
    )
    # Guard 1: NEVER transmit just because an API key env var is set!
    if not cfg["remote_enabled"]:
        return dict(
            ok=False, status="remote_disabled", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason="远端模型默认关闭（须显式传入 allow_remote=True 且设置 ARGOISM_R4_REMOTE_LLM=1）。",
            start=started, end=now(),
        )
    # Guard 2: Verify credential present without echoing it anywhere
    key = api_key if api_key is not None else os.environ.get("DEEPSEEK_API_KEY")
    if not key or not str(key).strip():
        return dict(
            ok=False, status="not_configured", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason="未配置 DEEPSEEK_API_KEY。",
            start=started, end=now(),
        )
    # Guard 3: Sanitize payload strictly (anonymous counts + approved menu keys ONLY)
    allowed_keys = list(menu.keys())
    if not allowed_keys:
        return dict(
            ok=False, status="invalid_action", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            reason="可用受限动作菜单为空。", start=started, end=now(),
        )
    safe_brief = {
        k: v for k, v in (brief or {}).items()
        if isinstance(v, (int, float, bool, str, type(None))) and k not in ("path", "file", "token", "key", "secret", "entity_map")
    }
    req_body = dict(
        model=cfg["model"],
        messages=[
            {"role": "system", "content": "Select exactly one tool key from menu as JSON {\"tool\": \"...\"}. Never invent tools."},
            {"role": "user", "content": canonical({"brief": safe_brief, "menu": allowed_keys})},
        ],
        response_format={"type": "json_object"},
        max_tokens=64,
        stream=False,
    )
    body_bytes = canonical(req_body).encode("utf-8")
    if len(body_bytes) > 4096:
        return dict(
            ok=False, status="budget_exceeded", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            reason="请求体超过 4KB 匿名计数上限，已拦截。", start=started, end=now(),
        )

    send = transport or _default_transport
    try:
        http_status, pkt = send(
            cfg["endpoint"],
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            body_bytes,
            timeout_s,
        )
    except TimeoutError:
        return dict(
            ok=False, status="timeout", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason="远端模型请求超时（未自动重试，状态待对账）。", start=started, end=now(),
        )
    except urllib.error.URLError as err:
        return dict(
            ok=False, status="timeout" if "timed out" in str(err).lower() else "http_error",
            decision_kind="deepseek_compat", source="deepseek_compat",
            selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason=f"网络调用失败（已隐藏凭据）：{str(err).replace(str(key), '[已隐藏]')[:120]}",
            start=started, end=now(),
        )

    if http_status != 200 or not isinstance(pkt, dict):
        return dict(
            ok=False, status="http_error", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason=f"供应商返回 HTTP {http_status}（未自动重试）。", start=started, end=now(),
        )

    usage = pkt.get("usage")
    if not isinstance(usage, dict) or not isinstance(usage.get("prompt_tokens"), int) or not isinstance(usage.get("completion_tokens"), int):
        return dict(
            ok=False, status="usage_missing", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            billed_usd=None, estimated_usd=None, pricing_verified=False,
            reason="响应缺少 token 用量计量，停止并对账。", start=started, end=now(),
        )

    est_usd = None
    if isinstance(rate_table, dict):
        p_rate = float(rate_table.get("prompt_per_1m", 0.0))
        c_rate = float(rate_table.get("completion_per_1m", 0.0))
        est_usd = round((usage["prompt_tokens"] * p_rate + usage["completion_tokens"] * c_rate) / 1e6, 8)
        if cfg["max_cost_usd"] > 0 and est_usd > cfg["max_cost_usd"]:
            return dict(
                ok=False, status="budget_exceeded", decision_kind="deepseek_compat",
                source="deepseek_compat", selected_tool=None, receipt_hash=None,
                usage=usage, estimated_usd=est_usd, billed_usd=None, pricing_verified=False,
                reason=f"估算费用 {est_usd} 超出预设上限 {cfg['max_cost_usd']}，已拒绝采用。",
                start=started, end=now(),
            )

    try:
        content = (((pkt.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
        parsed = json.loads(content)
        picked = parsed.get("tool") if isinstance(parsed, dict) else None
    except (ValueError, IndexError, TypeError):
        picked = None
    if picked not in menu:
        return dict(
            ok=False, status="invalid_action", decision_kind="deepseek_compat",
            source="deepseek_compat", selected_tool=None, receipt_hash=None,
            usage=usage, estimated_usd=est_usd, billed_usd=None, pricing_verified=False,
            reason=f"模型返回了菜单外或无效动作：{str(picked).replace(str(key), '[已隐藏]')[:60]}",
            start=started, end=now(),
        )

    r_hash = digest({
        "source": "deepseek_compat", "selected": picked, "brief": safe_brief,
        "request_sha": digest(req_body), "model": pkt.get("model") or cfg["model"],
    })
    return dict(
        ok=True,
        status="succeeded",
        decision_kind="deepseek_compat",
        source="deepseek_compat",
        model=pkt.get("model") or cfg["model"],
        selected_tool=picked,
        available=dict(menu),
        input_brief=safe_brief,
        usage=usage,
        estimated_usd=est_usd,
        billed_usd=None,
        pricing_verified=False,
        fallback_reason=None,
        request_sha256=digest(req_body),
        receipt_hash=r_hash,
        start=started,
        end=now(),
    )
