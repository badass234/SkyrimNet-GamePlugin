#!/usr/bin/env python3
"""Stateless OpenAI-compatible Cloud STT Proxy for SkyrimNet.

Accepts multipart/form-data POST /v1/audio/transcriptions from SkyrimNet's
external_whisper backend and forwards audio + stt_hints to Gemini Flash via
OpenRouter or Google Gemini API, with optional fallback to local Whisper.
"""

from __future__ import annotations

import argparse
import base64
import email.parser
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LOG = logging.getLogger("cloud_stt_proxy")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9001
DEFAULT_PROVIDER = "openrouter"
DEFAULT_OPENROUTER_MODEL = "google/gemini-2.5-flash"
DEFAULT_GOOGLE_MODEL = "gemini-2.5-flash"
DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_TIMEOUT_S = 15.0


def load_api_key_from_yaml(yaml_path: str) -> str:
    """Read openrouter.api_key from a local YAML file without logging its value."""
    with open(yaml_path, "r", encoding="utf-8") as fh:
        content = fh.read()
    match = re.search(
        r'^\s*api_key\s*:\s*["\']?([^"\'\r\n#]+)["\']?\s*(?:#.*)?$',
        content,
        flags=re.MULTILINE,
    )
    if not match:
        raise ValueError(f"api_key not found in {yaml_path}")
    return match.group(1).strip()


def parse_multipart_form(content_type: str, body: bytes) -> dict[str, Any]:
    """Parse multipart/form-data using Python stdlib email parser."""
    if not content_type or "multipart/form-data" not in content_type.lower():
        raise ValueError("Expected multipart/form-data content-type")

    raw_msg = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
        + body
    )
    msg = email.parser.BytesParser().parsebytes(raw_msg)
    if not msg.is_multipart():
        raise ValueError("Body is not valid multipart payload")

    fields: dict[str, Any] = {}
    for part in msg.get_payload():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is not None or name == "file":
            fields[name] = {
                "filename": filename or "audio.wav",
                "content_type": part.get_content_type() or "audio/wav",
                "data": payload,
            }
        else:
            fields[name] = payload.decode("utf-8", errors="replace").strip()
    return fields


def infer_audio_format(filename: str, mime_type: str) -> tuple[str, str]:
    """Return (short_format, clean_mime_type) for OpenRouter / Gemini."""
    ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
    mime = (mime_type or "").lower()
    if ext in ("wav", "wave") or "wav" in mime:
        return "wav", "audio/wav"
    if ext == "mp3" or "mpeg" in mime or "mp3" in mime:
        return "mp3", "audio/mpeg"
    if ext in ("ogg", "oga") or "ogg" in mime:
        return "ogg", "audio/ogg"
    if ext == "flac" or "flac" in mime:
        return "flac", "audio/flac"
    if ext in ("m4a", "mp4") or "mp4" in mime or "m4a" in mime:
        return "m4a", "audio/mp4"
    return "wav", "audio/wav"


def build_transcription_instruction(language: str, prompt_hints: str) -> str:
    """Build strict verbatim STT prompt that leverages SkyrimNet name hints."""
    lang = (language or "ru").strip()
    hints = re.sub(r"\s+", " ", (prompt_hints or "")).strip()
    lines = [
        "Transcribe the spoken audio verbatim into text.",
        f"Primary spoken language: {lang}. Preserve proper nouns and fantasy names accurately.",
        "Return ONLY the exact transcribed words with natural punctuation.",
        "Do NOT answer the speaker, do NOT add quotes, prefixes, labels, notes, or markdown.",
        "If the audio contains only silence or noise with no intelligible speech, return an empty string.",
    ]
    if hints:
        lines.append(
            "Likely Skyrim character names, places, and terms in context "
            f"(use exact spelling if heard): {hints[:800]}"
        )
    return "\n".join(lines)


def clean_transcript(raw_text: str) -> str:
    """Strip spurious markdown fences or surrounding quotes returned by an LLM."""
    text = (raw_text or "").strip()
    if not text:
        return ""
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"')
        or (text[0] == "'" and text[-1] == "'")
        or (text[0] == "«" and text[-1] == "»")
    ):
        text = text[1:-1].strip()
    return text


def build_openrouter_payload(
    *,
    model: str,
    audio_bytes: bytes,
    audio_format: str,
    language: str,
    prompt_hints: str,
) -> dict[str, Any]:
    """Construct OpenRouter chat/completions request body with input_audio."""
    encoded = base64.b64encode(audio_bytes).decode("ascii")
    instruction = build_transcription_instruction(language, prompt_hints)
    return {
        "model": model,
        "temperature": 0,
        "reasoning": {"effort": "none"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instruction},
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": encoded,
                            "format": audio_format,
                        },
                    },
                ],
            }
        ],
    }


def build_google_payload(
    *,
    audio_bytes: bytes,
    mime_type: str,
    language: str,
    prompt_hints: str,
) -> dict[str, Any]:
    """Construct Google Gemini generateContent request body with inline_data."""
    encoded = base64.b64encode(audio_bytes).decode("ascii")
    instruction = build_transcription_instruction(language, prompt_hints)
    return {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": instruction},
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": encoded,
                        }
                    },
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }


def extract_openrouter_text(response_json: dict[str, Any]) -> str:
    choices = response_json.get("choices") or []
    if not choices:
        raise ValueError(f"OpenRouter response missing choices: {response_json}")
    message = choices[0].get("message") or {}
    content = message.get("content", "")
    if isinstance(content, list):
        parts = [
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") in ("text", "output_text", None)
        ]
        content = "".join(parts)
    return clean_transcript(str(content))


def extract_google_text(response_json: dict[str, Any]) -> str:
    candidates = response_json.get("candidates") or []
    if not candidates:
        raise ValueError(f"Google Gemini response missing candidates: {response_json}")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    return clean_transcript(text)


class ProxyConfig:
    def __init__(
        self,
        *,
        provider: str = DEFAULT_PROVIDER,
        model: str = "",
        api_key: str = "",
        openrouter_url: str = DEFAULT_OPENROUTER_URL,
        google_url: str = DEFAULT_GOOGLE_URL,
        default_language: str = "ru",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        fallback_whisper_url: str = "",
    ) -> None:
        self.provider = (provider or DEFAULT_PROVIDER).lower()
        if not model:
            model = (
                DEFAULT_GOOGLE_MODEL
                if self.provider == "google"
                else DEFAULT_OPENROUTER_MODEL
            )
        self.model = model
        self.api_key = api_key
        self.openrouter_url = openrouter_url
        self.google_url = google_url.rstrip("/")
        self.default_language = default_language
        self.timeout_s = timeout_s
        self.fallback_whisper_url = fallback_whisper_url.strip()


def transcribe_via_cloud(
    config: ProxyConfig,
    *,
    audio_bytes: bytes,
    filename: str,
    mime_type: str,
    language: str,
    prompt_hints: str,
) -> str:
    """Send audio clip to configured cloud provider and return transcribed text."""
    if not config.api_key:
        raise RuntimeError(f"API key missing for provider '{config.provider}'")

    audio_format, clean_mime = infer_audio_format(filename, mime_type)

    if config.provider == "openrouter":
        payload = build_openrouter_payload(
            model=config.model,
            audio_bytes=audio_bytes,
            audio_format=audio_format,
            language=language or config.default_language,
            prompt_hints=prompt_hints,
        )
        req = urllib.request.Request(
            config.openrouter_url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {config.api_key}",
                "X-Title": "SkyrimNet-CloudSTT-Proxy",
            },
        )
        with urllib.request.urlopen(req, timeout=config.timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return extract_openrouter_text(body)

    if config.provider == "google":
        payload = build_google_payload(
            audio_bytes=audio_bytes,
            mime_type=clean_mime,
            language=language or config.default_language,
            prompt_hints=prompt_hints,
        )
        url = f"{config.google_url}/{config.model}:generateContent?key={config.api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=config.timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return extract_google_text(body)

    raise ValueError(f"Unsupported STT_PROVIDER: {config.provider}")


def forward_to_fallback_whisper(
    fallback_url: str, content_type: str, raw_body: bytes, timeout_s: float
) -> tuple[int, str, bytes]:
    """Forward the raw multipart payload unchanged to a fallback Whisper endpoint."""
    req = urllib.request.Request(
        fallback_url,
        data=raw_body,
        method="POST",
        headers={"Content-Type": content_type},
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return (
            resp.status,
            resp.headers.get("Content-Type", "application/json"),
            resp.read(),
        )


class CloudSTTHandler(BaseHTTPRequestHandler):
    server_version = "SkyrimNetCloudSTT/1.0"

    def __init__(self, *args: Any, config: ProxyConfig, **kwargs: Any) -> None:
        self.config = config
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), format % args)

    def _send_json(self, status: int, data: Any) -> None:
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        if self.path.rstrip("/") in ("/health", "/v1/health", ""):
            self._send_json(
                200,
                {
                    "status": "ok",
                    "provider": self.config.provider,
                    "model": self.config.model,
                    "has_api_key": bool(self.config.api_key),
                    "has_fallback": bool(self.config.fallback_whisper_url),
                },
            )
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/v1/audio/transcriptions":
            self._send_json(404, {"error": "not_found"})
            return

        content_length = int(self.headers.get("Content-Length", "0") or "0")
        if content_length <= 0:
            self._send_json(400, {"error": "empty_body"})
            return

        raw_body = self.rfile.read(content_length)
        content_type = self.headers.get("Content-Type", "")

        try:
            fields = parse_multipart_form(content_type, raw_body)
        except Exception as exc:
            self._send_json(400, {"error": f"invalid_multipart: {exc}"})
            return

        file_info = fields.get("file")
        if not isinstance(file_info, dict) or not file_info.get("data"):
            self._send_json(400, {"error": "missing_audio_file"})
            return

        language = str(fields.get("language") or self.config.default_language)
        prompt_hints = str(fields.get("prompt") or "")
        response_format = str(fields.get("response_format") or "json").lower()

        started = time.monotonic()
        try:
            text = transcribe_via_cloud(
                self.config,
                audio_bytes=file_info["data"],
                filename=file_info["filename"],
                mime_type=file_info["content_type"],
                language=language,
                prompt_hints=prompt_hints,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            LOG.info(
                "Transcribed %d bytes in %d ms via %s (%s): %d chars",
                len(file_info["data"]),
                elapsed_ms,
                self.config.provider,
                self.config.model,
                len(text),
            )
            if response_format == "text":
                encoded = text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            else:
                self._send_json(200, {"text": text})
        except Exception as exc:
            LOG.warning("Cloud STT error: %s", exc)
            if self.config.fallback_whisper_url:
                try:
                    status, ctype, fb_body = forward_to_fallback_whisper(
                        self.config.fallback_whisper_url,
                        content_type,
                        raw_body,
                        self.config.timeout_s,
                    )
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(fb_body)))
                    self.end_headers()
                    self.wfile.write(fb_body)
                    return
                except Exception as fb_exc:
                    LOG.error("Fallback Whisper also failed: %s", fb_exc)
            self._send_json(502, {"error": str(exc)})


def build_config_from_env_and_args(args: argparse.Namespace) -> ProxyConfig:
    provider = (args.provider or os.environ.get("STT_PROVIDER") or DEFAULT_PROVIDER).lower()
    model = args.model or os.environ.get("STT_MODEL") or ""
    api_key = ""
    if provider == "google":
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    else:
        api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not api_key and args.openrouter_yaml:
            api_key = load_api_key_from_yaml(args.openrouter_yaml)
    return ProxyConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        default_language=args.language or os.environ.get("STT_LANGUAGE", "ru"),
        timeout_s=float(args.timeout or os.environ.get("STT_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_S)),
        fallback_whisper_url=(
            args.fallback_whisper_url
            if args.fallback_whisper_url is not None
            else os.environ.get("FALLBACK_WHISPER_URL", "")
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stateless Cloud STT proxy for SkyrimNet")
    parser.add_argument("--host", default=os.environ.get("STT_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("STT_PORT", DEFAULT_PORT)))
    parser.add_argument("--provider", choices=["openrouter", "google"], default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument("--timeout", type=float, default=None)
    parser.add_argument("--openrouter-yaml", default=None)
    parser.add_argument("--fallback-whisper-url", default=None)
    parser.add_argument("--log-level", default=os.environ.get("STT_LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="[%(asctime)s] %(levelname)s %(message)s",
    )

    config = build_config_from_env_and_args(args)
    if not config.api_key:
        LOG.warning("Started without API key configured for provider '%s'", config.provider)

    handler_cls = partial(CloudSTTHandler, config=config)
    server = ThreadingHTTPServer((args.host, args.port), handler_cls)
    LOG.info(
        "Cloud STT proxy listening on http://%s:%d (provider=%s, model=%s)",
        args.host,
        args.port,
        config.provider,
        config.model,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Shutting down Cloud STT proxy")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
