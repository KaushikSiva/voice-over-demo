from __future__ import annotations

import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from email.parser import BytesParser
from email.policy import default
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
RUNS_DIR = BASE_DIR / "runs"


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv(BASE_DIR / ".env")

CLOUD_FUNCTIONS_DIR = BASE_DIR / "cloud-functions"
if CLOUD_FUNCTIONS_DIR.exists():
    sys.path.insert(0, str(CLOUD_FUNCTIONS_DIR / "api"))
    sys.path.insert(0, str(CLOUD_FUNCTIONS_DIR))

try:
    from voiceover_core import ClientError as EdgeClientError
    from voiceover_core import build_render_response as build_edge_render_response
    from voiceover_core import choose_available_voice_id as choose_edge_available_voice_id
except Exception:
    EdgeClientError = None
    build_edge_render_response = None
    choose_edge_available_voice_id = None


def env_int(name: str, default_value: int) -> int:
    try:
        return int(os.environ.get(name, str(default_value)))
    except ValueError:
        return default_value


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


def clean_filename(name: str) -> str:
    stem = Path(name or "upload.mp4").stem
    suffix = Path(name or "upload.mp4").suffix.lower() or ".mp4"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-") or "upload"
    suffix = re.sub(r"[^A-Za-z0-9.]+", "", suffix) or ".mp4"
    return f"{stem[:80]}{suffix[:12]}"


def safe_text(value: str, limit: int = 2000) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    return value[:limit].strip()


class ClientError(Exception):
    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


@dataclass
class UploadedFile:
    filename: str
    content_type: str
    data: bytes


@dataclass
class Segment:
    index: int
    start: float
    end: float
    target_seconds: float
    text: str
    estimated_words: int
    audio_seconds: float | None = None
    tempo: float = 1.0


def parse_multipart(handler: BaseHTTPRequestHandler) -> tuple[dict[str, str], dict[str, UploadedFile]]:
    content_type = handler.headers.get("Content-Type", "")
    if "multipart/form-data" not in content_type:
        raise ClientError("Expected multipart/form-data.")

    try:
        content_length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise ClientError("Invalid content length.") from exc

    max_bytes = env_int("MAX_UPLOAD_MB", 500) * 1024 * 1024
    if content_length <= 0:
        raise ClientError("Empty upload.")
    if content_length > max_bytes:
        raise ClientError(f"Upload is larger than MAX_UPLOAD_MB ({env_int('MAX_UPLOAD_MB', 500)} MB).", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    body = handler.rfile.read(content_length)
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    message = BytesParser(policy=default).parsebytes(header + body)

    fields: dict[str, str] = {}
    files: dict[str, UploadedFile] = {}

    if not message.is_multipart():
        raise ClientError("Malformed multipart payload.")

    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            files[name] = UploadedFile(filename=filename, content_type=part.get_content_type(), data=payload)
        else:
            charset = part.get_content_charset() or "utf-8"
            fields[name] = payload.decode(charset, errors="replace")

    return fields, files


def run_command(command: list[str], cwd: Path | None = None) -> str:
    process = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if process.returncode != 0:
        stderr = process.stderr.strip()[-3000:]
        stdout = process.stdout.strip()[-1000:]
        detail = stderr or stdout or f"Command exited with {process.returncode}"
        raise RuntimeError(detail)
    return process.stdout.strip()


def require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(f"{name} is required. Install FFmpeg and make sure {name} is on PATH.")


def probe_duration(path: Path) -> float:
    require_tool("ffprobe")
    output = run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    )
    try:
        duration = float(output)
    except ValueError as exc:
        raise RuntimeError(f"Could not read media duration for {path.name}.") from exc
    if duration <= 0:
        raise RuntimeError("Video duration must be greater than zero.")
    return duration


def video_has_audio(path: Path) -> bool:
    try:
        output = run_command(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(path),
            ]
        )
        return bool(output.strip())
    except RuntimeError:
        return False


def choose_segment_count(duration: float, custom_script: str) -> int:
    if custom_script.strip():
        sentence_count = max(1, len(split_sentences(custom_script)))
        return max(1, min(10, sentence_count))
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
    return max(7, min(10, math.ceil(duration / 32)))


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


def split_sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    pieces = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [piece.strip() for piece in pieces if piece.strip()]


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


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
        lines.insert(
            -1,
            "This section keeps the narration at the product level, connecting what is on screen to the larger workflow.",
        )

    if len(lines) > count:
        packed = chunk_sentences(" ".join(lines), count)
        return [line for line in packed if line]

    return lines[:count]


def build_segments(duration: float, fields: dict[str, str]) -> list[Segment]:
    brief = fields.get("brief", "")
    beats = fields.get("beats", "")
    audience = fields.get("audience", "viewers")
    tone = fields.get("tone", "executive")
    custom_script = fields.get("script", "")
    pace = fields.get("pace", "standard")

    count = choose_segment_count(duration, custom_script)
    timings = make_timing(duration, count)

    if custom_script.strip():
        chunks = chunk_sentences(custom_script, count)
    else:
        chunks = build_auto_lines(count, brief, beats, audience, tone)

    words_per_minute = {"calm": 125, "standard": 142, "brisk": 158}.get(pace, 142)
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


def elevenlabs_tts(text: str, output_path: Path, voice_id: str, previous_text: str, next_text: str) -> None:
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ELEVENLABS_API_KEY is missing from .env.")

    model_id = os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2").strip() or "eleven_multilingual_v2"
    output_format = os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_128").strip() or "mp3_44100_128"
    voice_settings = {
        "stability": env_float("ELEVENLABS_STABILITY", 0.58),
        "similarity_boost": env_float("ELEVENLABS_SIMILARITY_BOOST", 0.82),
        "style": env_float("ELEVENLABS_STYLE", 0.15),
        "use_speaker_boost": env_bool("ELEVENLABS_USE_SPEAKER_BOOST", True),
    }
    payload = {
        "text": text,
        "model_id": model_id,
        "voice_settings": voice_settings,
    }
    if previous_text:
        payload["previous_text"] = previous_text
    if next_text:
        payload["next_text"] = next_text

    query = urllib.parse.urlencode({"output_format": output_format})
    encoded_voice_id = urllib.parse.quote(voice_id, safe="")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{encoded_voice_id}?{query}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
            "xi-api-key": api_key,
        },
    )

    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            output_path.write_bytes(response.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ElevenLabs request failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach ElevenLabs: {exc.reason}") from exc


def atempo_chain(factor: float) -> str:
    factor = max(0.5, factor)
    filters: list[str] = []
    while factor > 2.0:
        filters.append("atempo=2.0")
        factor /= 2.0
    while factor < 0.5:
        filters.append("atempo=0.5")
        factor /= 0.5
    filters.append(f"atempo={factor:.5f}")
    return ",".join(filters)


def convert_segment_audio(input_path: Path, output_path: Path, max_seconds: float) -> tuple[float, float]:
    actual_seconds = probe_duration(input_path)
    tempo = 1.0
    if actual_seconds > max_seconds:
        tempo = min(1.8, max(1.0, actual_seconds / max_seconds))

    audio_filters = []
    if tempo > 1.001:
        audio_filters.append(atempo_chain(tempo))
    audio_filters.extend(["aresample=44100", "aformat=sample_fmts=s16:channel_layouts=stereo"])

    run_command(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-af",
            ",".join(audio_filters),
            "-acodec",
            "pcm_s16le",
            str(output_path),
        ]
    )
    return probe_duration(output_path), round(tempo, 3)


def create_silence(path: Path, seconds: float) -> None:
    run_command(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            f"{max(0.05, seconds):.3f}",
            "-acodec",
            "pcm_s16le",
            str(path),
        ]
    )


def concat_escape(path: Path) -> str:
    return "'" + str(path).replace("'", "'\\''") + "'"


def build_voiceover_track(run_dir: Path, segments: list[Segment], video_duration: float) -> Path:
    pieces_dir = run_dir / "audio_pieces"
    pieces_dir.mkdir(exist_ok=True)
    concat_paths: list[Path] = []
    current = 0.0

    for segment in segments:
        source_mp3 = run_dir / f"segment_{segment.index:02d}.mp3"
        segment_wav = pieces_dir / f"segment_{segment.index:02d}.wav"
        max_seconds = max(0.6, segment.target_seconds - 0.15)
        output_seconds, tempo = convert_segment_audio(source_mp3, segment_wav, max_seconds)
        segment.audio_seconds = round(output_seconds, 2)
        segment.tempo = tempo

        gap = max(0.0, segment.start - current)
        if gap > 0.04:
            silence_path = pieces_dir / f"silence_before_{segment.index:02d}.wav"
            create_silence(silence_path, gap)
            concat_paths.append(silence_path)
            current += gap

        concat_paths.append(segment_wav)
        current += output_seconds

    trailing = max(0.0, video_duration - current)
    if trailing > 0.04:
        silence_path = pieces_dir / "silence_trailing.wav"
        create_silence(silence_path, trailing)
        concat_paths.append(silence_path)

    concat_file = pieces_dir / "concat.txt"
    concat_file.write_text("".join(f"file {concat_escape(path)}\n" for path in concat_paths), encoding="utf-8")
    voiceover_path = run_dir / "voiceover.wav"
    run_command(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(voiceover_path)])
    return voiceover_path


def merge_video(input_path: Path, voiceover_path: Path, output_path: Path) -> None:
    require_tool("ffmpeg")
    has_audio = video_has_audio(input_path)

    if has_audio:
        base_command = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-i",
            str(voiceover_path),
            "-filter_complex",
            "[0:a]volume=0.16[a0];[1:a]volume=1.0[a1];[a0][a1]amix=inputs=2:duration=first:dropout_transition=0[a]",
            "-map",
            "0:v:0",
            "-map",
            "[a]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    else:
        base_command = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-i",
            str(voiceover_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_path),
        ]

    try:
        run_command(base_command)
    except RuntimeError:
        transcode_command = base_command.copy()
        video_codec_index = transcode_command.index("-c:v") + 1
        transcode_command[video_codec_index] = "libx264"
        insert_at = video_codec_index + 1
        transcode_command[insert_at:insert_at] = ["-preset", "veryfast", "-crf", "20"]
        run_command(transcode_command)


def write_artifacts(run_dir: Path, segments: list[Segment], duration: float) -> None:
    script_lines = []
    for segment in segments:
        script_lines.append(f"[{segment.start:.2f}s - {segment.end:.2f}s] {segment.text}")
    (run_dir / "script.txt").write_text("\n\n".join(script_lines) + "\n", encoding="utf-8")
    (run_dir / "plan.json").write_text(
        json.dumps({"duration": duration, "segments": [asdict(segment) for segment in segments]}, indent=2),
        encoding="utf-8",
    )


def render_project(input_path: Path, run_dir: Path, fields: dict[str, str]) -> dict:
    require_tool("ffmpeg")
    require_tool("ffprobe")

    duration = round(probe_duration(input_path), 2)
    segments = build_segments(duration, fields)
    write_artifacts(run_dir, segments, duration)

    voice_id = safe_text(fields.get("voice_id", ""), 160) or os.environ.get("ELEVENLABS_VOICE_ID", "").strip()
    api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()

    base_response = {
        "run_id": run_dir.name,
        "duration": duration,
        "input_url": f"/runs/{run_dir.name}/{input_path.name}",
        "script_url": f"/runs/{run_dir.name}/script.txt",
        "plan_url": f"/runs/{run_dir.name}/plan.json",
        "segments": [asdict(segment) for segment in segments],
    }

    if not api_key:
        missing = []
        missing.append("ELEVENLABS_API_KEY")
        return {
            **base_response,
            "status": "plan_ready",
            "message": f"Timed script created. Add {', '.join(missing)} to .env, then render again.",
        }

    if not voice_id:
        if choose_edge_available_voice_id is None:
            return {
                **base_response,
                "status": "plan_ready",
                "message": "Timed script created. Voice auto-selection is unavailable in this local run.",
            }
        voice_id = choose_edge_available_voice_id()

    for index, segment in enumerate(segments):
        previous_text = segments[index - 1].text if index > 0 else ""
        next_text = segments[index + 1].text if index < len(segments) - 1 else ""
        try:
            elevenlabs_tts(segment.text, run_dir / f"segment_{segment.index:02d}.mp3", voice_id, previous_text, next_text)
        except Exception as exc:
            if "paid_plan_required" not in str(exc) or choose_edge_available_voice_id is None:
                raise
            voice_id = choose_edge_available_voice_id({voice_id})
            elevenlabs_tts(segment.text, run_dir / f"segment_{segment.index:02d}.mp3", voice_id, previous_text, next_text)

    voiceover_path = build_voiceover_track(run_dir, segments, duration)
    output_path = run_dir / "final_voiceover.mp4"
    merge_video(input_path, voiceover_path, output_path)
    write_artifacts(run_dir, segments, duration)

    return {
        **base_response,
        "status": "complete",
        "message": "Voice-over rendered and synced.",
        "voiceover_url": f"/runs/{run_dir.name}/{voiceover_path.name}",
        "output_video_url": f"/runs/{run_dir.name}/{output_path.name}",
        "segments": [asdict(segment) for segment in segments],
    }


class AppHandler(BaseHTTPRequestHandler):
    server_version = "VoiceOverDemo/1.0"

    def log_message(self, format: str, *args) -> None:
        sys.stdout.write("%s - - [%s] %s\n" % (self.client_address[0], self.log_date_time_string(), format % args))

    def send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        data = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            self.serve_file(STATIC_DIR / "index.html")
            return
        if path in {"/api/config", "/edge-api/config"}:
            self.send_json(
                {
                    "mode": "local",
                    "ffmpeg": shutil.which("ffmpeg") is not None,
                    "ffprobe": shutil.which("ffprobe") is not None,
                    "elevenlabsConfigured": bool(os.environ.get("ELEVENLABS_API_KEY", "").strip()),
                    "autoVoiceSelection": True,
                    "modelId": os.environ.get("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2"),
                    "maxUploadMb": env_int("MAX_UPLOAD_MB", 500),
                    "serverlessVideoUpload": False,
                }
            )
            return
        if path.startswith("/static/"):
            relative = path.removeprefix("/static/")
            self.serve_safe_path(STATIC_DIR, relative)
            return
        if path.startswith("/runs/"):
            relative = path.removeprefix("/runs/")
            self.serve_safe_path(RUNS_DIR, relative, allow_range=True)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path not in {"/api/render", "/edge-api/render"}:
            self.send_json({"error": "Not found."}, HTTPStatus.NOT_FOUND)
            return

        try:
            content_type = self.headers.get("Content-Type", "")
            if "application/json" in content_type:
                if build_edge_render_response is None:
                    raise ClientError("Serverless render module is not available.")
                content_length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
                payload = json.loads(body or "{}")
                result = build_edge_render_response(payload)
                self.send_json(result)
                return

            fields, files = parse_multipart(self)
            if "video" not in files or not files["video"].data:
                raise ClientError("Upload a video file.")

            RUNS_DIR.mkdir(exist_ok=True)
            run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
            run_dir = RUNS_DIR / run_id
            run_dir.mkdir(parents=True, exist_ok=False)

            upload = files["video"]
            input_path = run_dir / clean_filename(upload.filename)
            input_path.write_bytes(upload.data)

            result = render_project(input_path, run_dir, fields)
            self.send_json(result)
        except json.JSONDecodeError:
            self.send_json({"error": "Invalid JSON body."}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            if EdgeClientError is not None and isinstance(exc, EdgeClientError):
                self.send_json({"error": str(exc)}, getattr(exc, "status", HTTPStatus.BAD_REQUEST))
                return
            if isinstance(exc, ClientError):
                self.send_json({"error": str(exc)}, exc.status)
                return
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def serve_safe_path(self, root: Path, relative: str, allow_range: bool = False) -> None:
        try:
            root_resolved = root.resolve()
            target = (root / urllib.parse.unquote(relative)).resolve()
            target.relative_to(root_resolved)
        except Exception:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        self.serve_file(target, allow_range=allow_range)

    def serve_file(self, path: Path, allow_range: bool = False) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        file_size = path.stat().st_size
        range_header = self.headers.get("Range") if allow_range else None

        if range_header:
            match = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if match:
                start_raw, end_raw = match.groups()
                start = int(start_raw) if start_raw else 0
                end = int(end_raw) if end_raw else file_size - 1
                end = min(end, file_size - 1)
                if start <= end:
                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.end_headers()
                    with path.open("rb") as file:
                        file.seek(start)
                        remaining = end - start + 1
                        while remaining > 0:
                            chunk = file.read(min(1024 * 256, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                    return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(file_size))
        if allow_range:
            self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        with path.open("rb") as file:
            shutil.copyfileobj(file, self.wfile)


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = env_int("PORT", 8787)
    RUNS_DIR.mkdir(exist_ok=True)
    address = (host, port)
    server = ThreadingHTTPServer(address, AppHandler)
    print(f"Voice-over Demo running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    server.serve_forever()


if __name__ == "__main__":
    main()
