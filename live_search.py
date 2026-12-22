"""RED: Vapi Function tool for live web search.

Run separately from the ESP32 audio bridge:
  pip install flask requests
  set TAVILY_API_KEY and NOVA_WEBHOOK_SECRET
  python live_search.py

Expose port 5050 over a trusted HTTPS tunnel (e.g., ngrok).
Configure Vapi Function tool to POST to https://YOUR-TUNNEL/vapi/tools
with header X-Nova-Secret equal to NOVA_WEBHOOK_SECRET.
"""

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from flask import Flask, jsonify, request

from dotenv import load_dotenv
load_dotenv()
app = Flask(__name__)
SEARCH_URL = "https://api.tavily.com/search"
API_KEY = os.getenv("TAVILY_API_KEY", "")
WEBHOOK_SECRET = os.getenv("NOVA_WEBHOOK_SECRET", "")


def live_search(query: str) -> str:
    if not API_KEY:
        raise RuntimeError("TAVILY_API_KEY is not configured")
    if not query or len(query) > 350:
        raise ValueError("The query must be 1 to 350 characters")

    current = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M IST")
    response = requests.post(
        SEARCH_URL,
        headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        json={
            "query": query,
            "search_depth": "basic",
            "max_results": 4,
            "include_answer": True,
        },
        timeout=16,
    )
    response.raise_for_status()
    payload = response.json()

    sources = []
    for item in payload.get("results", [])[:4]:
        sources.append({
            "title": str(item.get("title", ""))[:160],
            "url": str(item.get("url", ""))[:400],
            "published_date": item.get("published_date"),
            "summary": str(item.get("content", ""))[:600],
        })
    if not sources and not payload.get("answer"):
        return json.dumps({"checked_at": current, "message": "No relevant live results found."})
    return json.dumps({
        "checked_at": current,
        "query": query,
        "search_summary": str(payload.get("answer") or "")[:1400],
        "sources": sources,
        "note": "Search snippets are not guaranteed correct. Verify dates and use source-attributed wording.",
    }, ensure_ascii=False)


@app.get("/health")
def health():
    return jsonify({"status": "ok", "service": "red-live-search"})


@app.post("/vapi/tools")
def tools_handler():
    # Never expose a public, unauthenticated Vapi endpoint.
    if not WEBHOOK_SECRET or request.headers.get("X-Nova-Secret") != WEBHOOK_SECRET:
        return jsonify({"error": "unauthorized"}), 401

    body = request.get_json(silent=True) or {}
    message = body.get("message") or {}
    if message.get("type") != "tool-calls":
        return jsonify({"results": []})

    calls = message.get("toolCallList") or message.get("toolCalls") or []
    results = []
    for tool_call in calls:
        tool_id = tool_call.get("id") or tool_call.get("toolCallId")
        function = tool_call.get("function") or {}
        function_name = function.get("name")
        args = function.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        if not tool_id:
            continue
        if function_name != "search_live_web":
            results.append({"toolCallId": tool_id, "error": "Unknown tool"})
            continue
        query = args.get("query", "") if isinstance(args, dict) else ""
        try:
            output = live_search(query.strip() if isinstance(query, str) else "")
            results.append({"toolCallId": tool_id, "result": output})
        except (ValueError, requests.RequestException, RuntimeError) as exc:
            app.logger.warning("Live search error: %s", exc)
            results.append({"toolCallId": tool_id, "error": "Live web search was unavailable. Please try again."})
    return jsonify({"results": results})


if __name__ == "__main__":
    print("RED Live Search server ready on port 5050")
    app.run(host="127.0.0.1", port=5050, debug=False)
