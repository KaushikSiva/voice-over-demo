from __future__ import annotations

import base64
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass


class ClientError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Segment:
    index: int
    start: float
    end: float
    target_seconds: float
    text: str
    estimated_words: int
    audio_mime: str | None = None
    audio_base64: str | None = None
    audio_seconds: float | None = None
    tempo: float = 1.0


def env_float(name: str, default_value: float) -> float:
    try:
        return float(os.environ.get(name, str(default_value)))
    except ValueError:
        return default_value


def env_bool(name: str, default_value: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default_value
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def safe_text(value: str, limit: int = 2000) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    return value[:limit].strip()


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    pieces = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [piece.strip() for piece in pieces if piece.strip()]


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def choose_segment_count(duration: float, custom_script: str) -> int:
    if custom_script.strip():
        sentence_count = max(1, len(split_sentences(custom_script)))
        return max(1, min(8, sentence_count))
    if duration <= 12:
        return 2
    if duration <= 25:
        return 3
    if duration <= 50:
        return 4
    if duration <= 95:
        return 5
    if duration <= 150:
        return 6
    return max(7, min(8, math.ceil(duration / 35)))


def make_timing(duration: float, count: int) -> list[tuple[float, float]]:
    lead = min(1.2, max(0.35, duration * 0.035))
    tail = min(1.0, max(0.25, duration * 0.025))
    usable = max(0.8, duration - lead - tail)
    slot = usable / count
    timings: list[tuple[float, float]] = []

    for index in range(count):
        start = lead + index * slot
        end = lead + (index + 1) * slot
        if index == count - 1:
            end = min(duration - 0.1, duration - tail)
        timings.append((round(start, 2), round(max(start + 0.4, end), 2)))

    return timings


def chunk_sentences(text: str, count: int) -> list[str]:
    sentences = split_sentences(text)
    if not sentences:
        return []

    total_words = max(1, sum(word_count(sentence) for sentence in sentences))
    target_words = max(1, math.ceil(total_words / count))
    chunks: list[str] = []
    current: list[str] = []
    current_words = 0

    for sentence in sentences:
        sentence_words = word_count(sentence)
        should_flush = current and current_words + sentence_words > target_words and len(chunks) < count - 1
        if should_flush:
            chunks.append(" ".join(current))
            current = []
            current_words = 0
        current.append(sentence)
        current_words += sentence_words

    if current:
        chunks.append(" ".join(current))

    while len(chunks) < count:
        chunks.append("")

    return chunks[:count]


def trim_to_budget(text: str, max_words: int) -> str:
    sentences = split_sentences(text)
    selected: list[str] = []
    total_words = 0
    for sentence in sentences:
        sentence_words = word_count(sentence)
        if sentence_words == 0:
            continue
        if selected and total_words + sentence_words > max_words:
            break
        if not selected and sentence_words > max_words:
            break
        selected.append(sentence)
        total_words += sentence_words

    if selected:
        return " ".join(selected).strip()

    words = text.split()
    if len(words) <= max_words:
        return text.strip()
    trimmed_words = words[:max_words]
    weak_endings = {
        "a",
        "an",
        "and",
        "are",
        "be",
        "being",
        "for",
        "from",
        "is",
        "keeping",
        "move",
        "moves",
        "or",
        "showing",
        "the",
        "then",
        "to",
        "toward",
        "with",
    }
    while len(trimmed_words) > 5 and trimmed_words[-1].strip(".,;:!?").lower() in weak_endings:
        trimmed_words.pop()
    trimmed = " ".join(trimmed_words).rstrip(",;:")
    if not trimmed.endswith((".", "!", "?")):
        trimmed += "."
    return trimmed


def extract_beats(raw_beats: str) -> list[str]:
    lines = re.split(r"[\n;]+", raw_beats or "")
    beats = []
    for line in lines:
        line = re.sub(r"^\s*[-*\d.)]+\s*", "", line).strip()
        line = safe_text(line, 140)
        if line:
            beats.append(line)
    return beats[:8]


def compact_topic(brief: str) -> str:
    brief = safe_text(brief, 260)
    if not brief:
        return "the workflow shown on screen"
    first = re.split(r"(?<=[.!?])\s+", brief)[0]
    if word_count(first) > 18:
        first = " ".join(first.split()[:18]).rstrip(",;:")
    return first.rstrip(".")


def build_auto_lines(count: int, brief: str, raw_beats: str, audience: str, tone: str) -> list[str]:
    topic = compact_topic(brief)
    audience = safe_text(audience, 80) or "viewers"
    beats = extract_beats(raw_beats)
    tone = (tone or "executive").strip().lower()

    if tone == "warm":
        outcome_phrase = "easy to follow and simple to trust"
        close_phrase = "clear, polished, and ready to share"
    elif tone == "crisp":
        outcome_phrase = "clear, fast, and focused on the result"
        close_phrase = "direct, polished, and ready for review"
    else:
        outcome_phrase = "clear, outcome-focused, and easy to evaluate"
        close_phrase = "professional, concise, and ready for decision makers"

    intro = f"This video gives {audience} a high-level look at {topic}, focusing on what matters instead of every small step."
    closing = f"The final takeaway is {outcome_phrase}. The finished story should feel {close_phrase}."

    if beats and count <= 2:
        joined = ", then ".join(beats[:2])
        lines = [intro, f"This short version highlights {joined}, with the narration staying focused on the result."]
    elif beats:
        middle_slots = count - 2
        groups = [[] for _ in range(middle_slots)]
        for index, beat in enumerate(beats):
            groups[index % middle_slots].append(beat)

        middle_lines = []
        for group in groups:
            if not group:
                middle_lines.append("This section connects what is on screen to the larger workflow, keeping attention on the outcome.")
            elif len(group) == 1:
                middle_lines.append(f"This moment highlights {group[0]}, keeping attention on the outcome it supports.")
            else:
                middle_lines.append(f"This section moves from {group[0]} to {group[-1]}, keeping the result clear.")
        lines = [intro, *middle_lines, closing]
    else:
        lines = [
            intro,
            "At the start, the viewer can see the goal clearly. The workflow is framed around the outcome, not the mechanics behind it.",
            "From there, the main actions come together in a clean sequence. Each step supports the next without adding unnecessary detail.",
            "The key value is the flow from input to result. The video shows how the experience stays practical and easy to follow.",
            "By the end, the process feels complete. The viewer understands what happened, why it matters, and what the result enables.",
            closing,
        ]

    while len(lines) < count:
        lines.insert(-1, "This section keeps the narration at the product level, connecting what is on screen to the larger workflow.")

    if len(lines) > count:
        packed = chunk_sentences(" ".join(lines), count)
        return [line for line in packed if line]

    return lines[:count]


def build_segments(duration: float, payload: dict) -> list[Segment]:
    if duration <= 0:
        raise ClientError("Video duration must be greater than zero.")
    if duration > 600:
        raise ClientError("For this serverless demo, use videos up to 10 minutes.")

    brief = payload.get("brief", "")
    beats = payload.get("beats", "")
    audience = payload.get("audience", "viewers")
    tone = payload.get("tone", "executive")
    custom_script = payload.get("script", "")
    pace = payload.get("pace", "standard")

    count = choose_segment_count(duration, custom_script)
    timings = make_timing(duration, count)

    if str(custom_script).strip():
        chunks = chunk_sentences(str(custom_script), count)
    else:
        chunks = build_auto_lines(count, str(brief), str(beats), str(audience), str(tone))

    words_per_minute = {"calm": 125, "standard": 142, "brisk": 158}.get(str(pace), 142)
    segments: list[Segment] = []

    for index, (start, end) in enumerate(timings):
        target_seconds = max(0.4, end - start)
        word_budget = max(8, min(46, int((target_seconds * words_per_minute / 60) * 0.96)))
        text = trim_to_budget(chunks[index] if index < len(chunks) else "", word_budget)
        if not text:
            text = "The narration stays focused on the high-level result shown in this part of the video."
        segments.append(
            Segment(
                index=index + 1,
                start=start,
                end=end,
                target_seconds=round(target_seconds, 2),
                text=text,
                estimated_words=word_count(text),
            )
        )

    return segments


def elevenlabs_api_key() -> str:
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()


def elevenlabs_get_json(path: str, params: dict[str, str] | None = None) -> dict:
    api_key = elevenlabs_api_key()
    if not api_key:
        raise ClientError("ELEVENLABS_API_KEY is missing from environment variables.", 500)

    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    request = urllib.request.Request(
        f"https://api.elevenlabs.io{path}{query}",
        method="GET",
        headers={"xi-api-key": api_key},
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ClientError(f"ElevenLabs voices request failed ({exc.code}): {detail}", 502) from exc
    except urllib.error.URLError as exc:
        raise ClientError(f"Could not reach ElevenLabs: {exc.reason}", 502) from exc


def voice_is_library_like(voice: dict) -> bool:
    sharing = voice.get("sharing") or {}
    return bool(sharing.get("enabled_in_library") or sharing.get("public_owner_id") or sharing.get("original_voice_id"))


def voice_is_allowed_for_free_api(voice: dict, allow_default: bool = False) -> bool:
    category = str(voice.get("category", "")).strip().lower()
    if category in {"cloned", "professional", "instant_voice_clone", "professional_voice_clone"}:
        return False
    if voice_is_library_like(voice):
        return False
    return category == "generated" or (allow_default and category == "premade")


def choose_available_voice_id(exclude: set[str] | None = None) -> str:
    exclude = exclude or set()
    queries = [
        {"voice_type": "non-community", "page_size": "100"},
        {"voice_type": "default", "page_size": "100"},
        {"page_size": "100"},
    ]

    for params in queries:
        voices = elevenlabs_get_json("/v2/voices", params).get("voices", [])
        usable = []
        for voice in voices:
            voice_id = str(voice.get("voice_id", "")).strip()
            if not voice_id or voice_id in exclude:
                continue
            if not voice_is_allowed_for_free_api(voice, allow_default=params.get("voice_type") == "default"):
                continue
            usable.append(voice)

        if usable:
            preferred_categories = {"generated": 0, "premade": 1}
            usable.sort(key=lambda item: preferred_categories.get(str(item.get("category", "")), 9))
            return str(usable[0]["voice_id"])

    raise ClientError(
        "No API-usable ElevenLabs voice was found for this plan. Create a generated voice in ElevenLabs My Voices, or upgrade the account to use cloned/library voices through the API.",
        402,
    )


def elevenlabs_tts(text: str, voice_id: str, previous_text: str, next_text: str) -> bytes:
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        raise ClientError("ELEVENLABS_API_KEY is missing from environment variables.", 500)

    model_id = os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2").strip() or "eleven_multilingual_v2"
    output_format = os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_128").strip() or "mp3_44100_128"
    voice_settings = {
        "stability": env_float("ELEVENLABS_STABILITY", 0.58),
        "similarity_boost": env_float("ELEVENLABS_SIMILARITY_BOOST", 0.82),
        "style": env_float("ELEVENLABS_STYLE", 0.15),
        "use_speaker_boost": env_bool("ELEVENLABS_USE_SPEAKER_BOOST", True),
    }
    body = {
        "text": text,
        "model_id": model_id,
        "voice_settings": voice_settings,
    }
    if previous_text:
        body["previous_text"] = previous_text
    if next_text:
        body["next_text"] = next_text

    query = urllib.parse.urlencode({"output_format": output_format})
    encoded_voice_id = urllib.parse.quote(voice_id, safe="")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{encoded_voice_id}?{query}"
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
            "xi-api-key": api_key,
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ClientError(f"ElevenLabs request failed ({exc.code}): {detail}", 502) from exc
    except urllib.error.URLError as exc:
        raise ClientError(f"Could not reach ElevenLabs: {exc.reason}", 502) from exc


def should_retry_with_another_voice(error: Exception) -> bool:
    message = str(error)
    blocked_codes = {
        "paid_plan_required",
        "subscription_required",
        "ivc_not_permitted",
        "voice_not_found",
        "voice_not_allowed",
    }
    return any(code in message for code in blocked_codes)


def build_render_response(payload: dict) -> dict:
    try:
        duration = round(float(payload.get("duration", 0)), 2)
    except (TypeError, ValueError) as exc:
        raise ClientError("duration must be a number.") from exc

    segments = build_segments(duration, payload)
    voice_id = safe_text(payload.get("voice_id", ""), 160) or os.environ.get("ELEVENLABS_VOICE_ID", "").strip()
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()

    base_response = {
        "duration": duration,
        "segments": [asdict(segment) for segment in segments],
        "script": "\n\n".join(f"[{segment.start:.2f}s - {segment.end:.2f}s] {segment.text}" for segment in segments) + "\n",
    }

    if not api_key:
        missing = []
        missing.append("ELEVENLABS_API_KEY")
        return {
            **base_response,
            "status": "plan_ready",
            "message": f"Timed script created. Add {', '.join(missing)} to Makers environment variables, then render again.",
        }

    if not voice_id:
        voice_id = choose_available_voice_id()

    for index, segment in enumerate(segments):
        previous_text = segments[index - 1].text if index > 0 else ""
        next_text = segments[index + 1].text if index < len(segments) - 1 else ""
        excluded_voice_ids = {voice_id}
        for attempt in range(4):
            try:
                audio = elevenlabs_tts(segment.text, voice_id, previous_text, next_text)
                break
            except ClientError as exc:
                if not should_retry_with_another_voice(exc) or attempt == 3:
                    raise
                voice_id = choose_available_voice_id(excluded_voice_ids)
                excluded_voice_ids.add(voice_id)
        segment.audio_mime = "audio/mpeg"
        segment.audio_base64 = base64.b64encode(audio).decode("ascii")

    return {
        **base_response,
        "status": "complete",
        "message": "Voice-over generated. Preview and export run in the browser.",
        "segments": [asdict(segment) for segment in segments],
    }


def public_config() -> dict:
    return {
        "mode": "edgeone",
        "ffmpeg": False,
        "ffprobe": False,
        "elevenlabsConfigured": bool(os.environ.get("ELEVENLABS_API_KEY", "").strip()),
        "autoVoiceSelection": True,
        "modelId": os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2"),
        "maxUploadMb": 0,
        "serverlessVideoUpload": False,
    }
