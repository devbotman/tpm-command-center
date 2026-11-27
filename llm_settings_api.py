"""
llm_settings_api.py — dashboard endpoints for choosing the scoring LLM
======================================================================
Registered in server.py. Backs the "AI Model" page in dashboard.html.

  GET  /api/llm/settings   current choice, models, whether a key is saved (never the key)
  POST /api/llm/settings   {provider, claude_model, ollama_model, fallback}
  POST /api/llm/key        {api_key}   only from this computer (localhost), never from the phone
  POST /api/llm/test       {provider?} one tiny call to check the connection
  GET  /api/llm/usage      Claude spend: today, 7 days, month, all time, last scoring run
"""
import ipaddress

from flask import Blueprint, jsonify, request

import llm

bp = Blueprint("llm_settings", __name__)


def _is_loopback() -> bool:
    try:
        ip = ipaddress.ip_address(request.remote_addr or "")
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


@bp.route("/api/llm/settings", methods=["GET"])
def llm_get_settings():
    s = llm.get_settings()
    s["can_set_key"] = _is_loopback()
    return jsonify(s)


@bp.route("/api/llm/settings", methods=["POST"])
def llm_save_settings():
    body = request.get_json(silent=True) or {}
    allowed = {k: body[k] for k in ("provider", "claude_model", "ollama_model", "fallback") if k in body}
    try:
        s = llm.save_settings(allowed)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    s["can_set_key"] = _is_loopback()
    return jsonify(s)


@bp.route("/api/llm/key", methods=["POST"])
def llm_save_key():
    # The key is a secret that costs money if leaked, so it can only be typed
    # in on the computer running the server, like the Admin tools.
    if not _is_loopback():
        return jsonify({"error": "For safety, the API key can only be entered on the computer "
                                 "running the server (open http://localhost:5050 there)."}), 403
    body = request.get_json(silent=True) or {}
    try:
        llm.save_api_key(body.get("api_key", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    s = llm.get_settings()
    s["can_set_key"] = True
    return jsonify(s)


@bp.route("/api/llm/usage", methods=["GET"])
def llm_usage():
    """Claude spend from llm_usage.jsonl (Ollama is free and not logged)."""
    return jsonify(llm.usage_summary())


@bp.route("/api/llm/test", methods=["POST"])
def llm_test():
    body = request.get_json(silent=True) or {}
    provider = body.get("provider")
    if provider not in (None, "ollama", "claude"):
        return jsonify({"error": "provider must be 'ollama' or 'claude'"}), 400
    return jsonify(llm.test_connection(provider))
