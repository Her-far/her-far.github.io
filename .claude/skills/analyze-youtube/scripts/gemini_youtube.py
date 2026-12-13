#!/usr/bin/env python3
"""Analyze a public YouTube video with Gemini without retaining the request."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODEL = "gemini-3.7-flash"
ENV_KEYS = {
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL",
    "MAX_OUTPUT_TOKENS_BRIEF", "MAX_OUTPUT_TOKENS_QUESTION",
    "MAX_OUTPUT_TOKENS_TRANSCRIPT",
}
SKILL_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"

PROMPTS = {
    "brief": """Analyze this public YouTube video for another AI assistant that needs to understand it accurately. Return concise Markdown with:
1. Thesis and purpose
2. Timestamped chapter outline
3. Key claims, reasoning, examples, and recommendations
4. Important visual information that captions alone would miss
5. Terms, people, products, or sources mentioned
6. Caveats, uncertainty, and claims worth verifying
7. A short faithful synthesis
Distinguish explicit statements from inference. Use timestamps wherever useful. Do not invent quotes.""",
    "transcript": """Create a detailed timestamped transcript-like record of this public YouTube video. Capture the substantive spoken content, speaker changes when clear, and important visual context. Mark uncertain wording explicitly. Do not claim verbatim accuracy unless the words are directly discernible. End with a concise outline of the video's argument.""",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Analyze a public YouTube video through Gemini video input."
    )
    parser.add_argument("--url", help="Public youtube.com or youtu.be URL")
    parser.add_argument(
        "--mode", choices=("brief", "question", "transcript"), default="brief"
    )
    parser.add_argument("--question", help="Focused question for --mode question")
    parser.add_argument(
        "--model", default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    )
    parser.add_argument("--output", type=Path, help="Write Markdown output here")
    parser.add_argument(
        "--check-credentials", action="store_true", help="Check key availability only"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print a sanitized request without calling Gemini",
    )
    return parser.parse_args()


def load_dotenv(path: Path = SKILL_ENV_PATH) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in ENV_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            os.environ.setdefault(key, value)


def load_api_key() -> tuple[str | None, str | None]:
    value = os.environ.get("GOOGLE_API_KEY")
    if value:
        return value, "GOOGLE_API_KEY"
    value = os.environ.get("GEMINI_API_KEY")
    if value:
        return value, "GEMINI_API_KEY"
    return None, None


def validate_url(value: str | None) -> str:
    if not value:
        raise ValueError("--url is required unless a setup command is used")
    parsed = urllib.parse.urlparse(value)
    host = (parsed.hostname or "").lower()
    valid_host = host == "youtu.be" or host == "youtube.com" or host.endswith(
        ".youtube.com"
    )
    if parsed.scheme != "https" or not valid_host:
        raise ValueError("URL must be an HTTPS youtube.com or youtu.be link")
    return value


def build_prompt(args: argparse.Namespace) -> str:
    if args.mode == "question":
        if not args.question:
            raise ValueError("--question is required for --mode question")
        return (
            "Answer the following question about this public YouTube video. "
            "Use timestamped evidence, separate explicit statements from inference, "
            "and say when the video does not support a conclusion.\n\nQuestion: "
            + args.question
        )
    return PROMPTS[args.mode]


DEFAULT_MAX_TOKENS = {"brief": 8_000, "question": 8_000, "transcript": 16_000}


def resolve_max_tokens(mode: str) -> int:
    env_value = os.environ.get(f"MAX_OUTPUT_TOKENS_{mode.upper()}")
    if env_value:
        return int(env_value)
    return DEFAULT_MAX_TOKENS[mode]


def build_payload(args: argparse.Namespace, video_url: str) -> dict:
    max_tokens = resolve_max_tokens(args.mode)
    return {
        "model": args.model,
        "store": False,
        "input": [
            {"type": "text", "text": build_prompt(args)},
            {"type": "video", "uri": video_url},
        ],
        "generation_config": {
            "thinking_level": "low",
            "max_output_tokens": max_tokens,
        },
    }


def extract_text(response: dict) -> str:
    chunks: list[str] = []
    for step in response.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if block.get("type") == "text" and block.get("text"):
                chunks.append(block["text"])
    if not chunks:
        status = response.get("status", "unknown")
        raise RuntimeError(f"Gemini returned no text output (status: {status})")
    return "\n".join(chunks).strip() + "\n"


def safe_http_error(exc: urllib.error.HTTPError) -> str:
    raw = exc.read().decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw)
        detail = parsed.get("error", {}).get("message") or "request rejected"
    except (json.JSONDecodeError, AttributeError):
        detail = "request rejected"
    return f"Gemini API HTTP {exc.code}: {str(detail)[:500]}"


def call_gemini(payload: dict, api_key: str) -> dict:
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(safe_http_error(exc)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini API request failed: {exc.reason}") from exc


def main() -> int:
    load_dotenv()
    args = parse_args()

    api_key, source = load_api_key()

    if args.check_credentials:
        if source:
            print(f"Gemini credential available via {source}; value not displayed.")
            return 0
        print(
            "No Gemini credential found. Add GEMINI_API_KEY to the skill's .env file.",
            file=sys.stderr,
        )
        return 2

    try:
        video_url = validate_url(args.url)
        payload = build_payload(args, video_url)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if not api_key:
        print(
            "error: no Gemini credential found; add it to the skill's .env file",
            file=sys.stderr,
        )
        return 2

    try:
        result = extract_text(call_gemini(payload, api_key))
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result, encoding="utf-8")
        print(f"Wrote analysis to {args.output}")
    else:
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
