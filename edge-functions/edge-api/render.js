const BASE64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
    },
  });
}

function clientError(message, status = 400) {
  const error = new Error(message);
  error.status = status;
  return error;
}

function safeText(value, limit = 2000) {
  return String(value || "").replace(/\s+/g, " ").trim().slice(0, limit).trim();
}

function splitSentences(text) {
  const clean = safeText(text, 10000);
  if (!clean) return [];
  return clean.split(/(?<=[.!?])\s+|\n+/).map((item) => item.trim()).filter(Boolean);
}

function wordCount(text) {
  const matches = String(text || "").match(/[A-Za-z0-9']+/g);
  return matches ? matches.length : 0;
}

function chooseSegmentCount(duration, customScript) {
  if (safeText(customScript)) {
    return Math.max(1, Math.min(8, splitSentences(customScript).length || 1));
  }
  if (duration <= 12) return 2;
  if (duration <= 25) return 3;
  if (duration <= 50) return 4;
  if (duration <= 95) return 5;
  if (duration <= 150) return 6;
  return Math.max(7, Math.min(8, Math.ceil(duration / 35)));
}

function makeTiming(duration, count) {
  const lead = Math.min(1.2, Math.max(0.35, duration * 0.035));
  const tail = Math.min(1.0, Math.max(0.25, duration * 0.025));
  const usable = Math.max(0.8, duration - lead - tail);
  const slot = usable / count;
  const timings = [];

  for (let index = 0; index < count; index += 1) {
    const start = lead + index * slot;
    let end = lead + (index + 1) * slot;
    if (index === count - 1) {
      end = Math.min(duration - 0.1, duration - tail);
    }
    timings.push([Number(start.toFixed(2)), Number(Math.max(start + 0.4, end).toFixed(2))]);
  }
  return timings;
}

function chunkSentences(text, count) {
  const sentences = splitSentences(text);
  if (!sentences.length) return [];

  const totalWords = Math.max(1, sentences.reduce((sum, sentence) => sum + wordCount(sentence), 0));
  const targetWords = Math.max(1, Math.ceil(totalWords / count));
  const chunks = [];
  let current = [];
  let currentWords = 0;

  for (const sentence of sentences) {
    const sentenceWords = wordCount(sentence);
    if (current.length && currentWords + sentenceWords > targetWords && chunks.length < count - 1) {
      chunks.push(current.join(" "));
      current = [];
      currentWords = 0;
    }
    current.push(sentence);
    currentWords += sentenceWords;
  }

  if (current.length) chunks.push(current.join(" "));
  while (chunks.length < count) chunks.push("");
  return chunks.slice(0, count);
}

function trimToBudget(text, maxWords) {
  const selected = [];
  let totalWords = 0;
  for (const sentence of splitSentences(text)) {
    const sentenceWords = wordCount(sentence);
    if (!sentenceWords) continue;
    if (selected.length && totalWords + sentenceWords > maxWords) break;
    if (!selected.length && sentenceWords > maxWords) break;
    selected.push(sentence);
    totalWords += sentenceWords;
  }
  if (selected.length) return selected.join(" ").trim();

  const words = String(text || "").split(/\s+/).filter(Boolean);
  if (words.length <= maxWords) return String(text || "").trim();
  const weakEndings = new Set([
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
  ]);
  const trimmed = words.slice(0, maxWords);
  while (trimmed.length > 5 && weakEndings.has(trimmed.at(-1).replace(/[.,;:!?]/g, "").toLowerCase())) {
    trimmed.pop();
  }
  let result = trimmed.join(" ").replace(/[,;:]+$/, "");
  if (!/[.!?]$/.test(result)) result += ".";
  return result;
}

function extractBeats(rawBeats) {
  return String(rawBeats || "")
    .split(/[\n;]+/)
    .map((line) => safeText(line.replace(/^\s*[-*\d.)]+\s*/, ""), 140))
    .filter(Boolean)
    .slice(0, 8);
}

function compactTopic(brief) {
  const clean = safeText(brief, 260);
  if (!clean) return "the workflow shown on screen";
  let first = clean.split(/(?<=[.!?])\s+/)[0];
  if (wordCount(first) > 18) {
    first = first.split(/\s+/).slice(0, 18).join(" ").replace(/[,;:]+$/, "");
  }
  return first.replace(/\.$/, "");
}

function buildAutoLines(count, brief, rawBeats, audience, tone) {
  const topic = compactTopic(brief);
  const cleanAudience = safeText(audience, 80) || "viewers";
  const beats = extractBeats(rawBeats);
  const cleanTone = String(tone || "executive").trim().toLowerCase();

  let outcomePhrase = "clear, outcome-focused, and easy to evaluate";
  let closePhrase = "professional, concise, and ready for decision makers";
  if (cleanTone === "warm") {
    outcomePhrase = "easy to follow and simple to trust";
    closePhrase = "clear, polished, and ready to share";
  } else if (cleanTone === "crisp") {
    outcomePhrase = "clear, fast, and focused on the result";
    closePhrase = "direct, polished, and ready for review";
  }

  const intro = `This video gives ${cleanAudience} a high-level look at ${topic}, focusing on what matters instead of every small step.`;
  const closing = `The final takeaway is ${outcomePhrase}. The finished story should feel ${closePhrase}.`;

  if (beats.length && count <= 2) {
    const joined = beats.slice(0, 2).join(", then ");
    return [intro, `This short version highlights ${joined}, with the narration staying focused on the result.`];
  }

  if (beats.length) {
    const middleSlots = count - 2;
    const groups = Array.from({ length: middleSlots }, () => []);
    beats.forEach((beat, index) => groups[index % middleSlots].push(beat));
    const middleLines = groups.map((group) => {
      if (!group.length) {
        return "This section connects what is on screen to the larger workflow, keeping attention on the outcome.";
      }
      if (group.length === 1) {
        return `This moment highlights ${group[0]}, keeping attention on the outcome it supports.`;
      }
      return `This section moves from ${group[0]} to ${group[group.length - 1]}, keeping the result clear.`;
    });
    return [intro, ...middleLines, closing];
  }

  const lines = [
    intro,
    "At the start, the viewer can see the goal clearly. The workflow is framed around the outcome, not the mechanics behind it.",
    "From there, the main actions come together in a clean sequence. Each step supports the next without adding unnecessary detail.",
    "The key value is the flow from input to result. The video shows how the experience stays practical and easy to follow.",
    "By the end, the process feels complete. The viewer understands what happened, why it matters, and what the result enables.",
    closing,
  ];

  while (lines.length < count) {
    lines.splice(lines.length - 1, 0, "This section keeps the narration at the product level, connecting what is on screen to the larger workflow.");
  }
  return lines.length > count ? chunkSentences(lines.join(" "), count).filter(Boolean) : lines.slice(0, count);
}

function buildSegments(duration, payload) {
  if (!(duration > 0)) throw clientError("Video duration must be greater than zero.");
  if (duration > 600) throw clientError("For this serverless demo, use videos up to 10 minutes.");

  const count = chooseSegmentCount(duration, payload.script || "");
  const timings = makeTiming(duration, count);
  const chunks = safeText(payload.script)
    ? chunkSentences(payload.script, count)
    : buildAutoLines(count, payload.brief || "", payload.beats || "", payload.audience || "viewers", payload.tone || "executive");

  const pace = String(payload.pace || "standard");
  const wordsPerMinute = { calm: 125, standard: 142, brisk: 158 }[pace] || 142;

  return timings.map(([start, end], index) => {
    const targetSeconds = Math.max(0.4, end - start);
    const wordBudget = Math.max(8, Math.min(46, Math.floor((targetSeconds * wordsPerMinute) / 60 * 0.96)));
    let text = trimToBudget(chunks[index] || "", wordBudget);
    if (!text) text = "The narration stays focused on the high-level result shown in this part of the video.";
    return {
      index: index + 1,
      start,
      end,
      target_seconds: Number(targetSeconds.toFixed(2)),
      text,
      estimated_words: wordCount(text),
      audio_mime: null,
      audio_base64: null,
      audio_seconds: null,
      tempo: 1.0,
    };
  });
}

function base64Encode(bytes) {
  let output = "";
  let index = 0;
  for (; index + 2 < bytes.length; index += 3) {
    const value = (bytes[index] << 16) | (bytes[index + 1] << 8) | bytes[index + 2];
    output += BASE64_CHARS[(value >> 18) & 63];
    output += BASE64_CHARS[(value >> 12) & 63];
    output += BASE64_CHARS[(value >> 6) & 63];
    output += BASE64_CHARS[value & 63];
  }
  if (index < bytes.length) {
    let value = bytes[index] << 16;
    output += BASE64_CHARS[(value >> 18) & 63];
    if (index + 1 < bytes.length) {
      value |= bytes[index + 1] << 8;
      output += BASE64_CHARS[(value >> 12) & 63];
      output += BASE64_CHARS[(value >> 6) & 63];
      output += "=";
    } else {
      output += BASE64_CHARS[(value >> 12) & 63];
      output += "==";
    }
  }
  return output;
}

async function elevenLabsTts(text, voiceId, previousText, nextText, env) {
  const apiKey = env.ELEVENLABS_API_KEY || "";
  if (!apiKey) throw clientError("ELEVENLABS_API_KEY is missing from environment variables.", 500);

  const modelId = env.ELEVENLABS_MODEL_ID || "eleven_multilingual_v2";
  const outputFormat = env.ELEVENLABS_OUTPUT_FORMAT || "mp3_44100_128";
  const voiceSettings = {
    stability: Number(env.ELEVENLABS_STABILITY || 0.58),
    similarity_boost: Number(env.ELEVENLABS_SIMILARITY_BOOST || 0.82),
    style: Number(env.ELEVENLABS_STYLE || 0.15),
    use_speaker_boost: String(env.ELEVENLABS_USE_SPEAKER_BOOST || "true").toLowerCase() !== "false",
  };
  const body = { text, model_id: modelId, voice_settings: voiceSettings };
  if (previousText) body.previous_text = previousText;
  if (nextText) body.next_text = nextText;

  const url = `https://api.elevenlabs.io/v1/text-to-speech/${encodeURIComponent(voiceId)}?output_format=${encodeURIComponent(outputFormat)}`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      accept: "audio/mpeg",
      "content-type": "application/json",
      "xi-api-key": apiKey,
    },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    const detail = await response.text();
    throw clientError(`ElevenLabs request failed (${response.status}): ${detail}`, 502);
  }
  return new Uint8Array(await response.arrayBuffer());
}

async function elevenLabsJson(path, params, env) {
  const apiKey = env.ELEVENLABS_API_KEY || "";
  if (!apiKey) throw clientError("ELEVENLABS_API_KEY is missing from environment variables.", 500);

  const url = new URL(`https://api.elevenlabs.io${path}`);
  for (const [key, value] of Object.entries(params || {})) {
    url.searchParams.set(key, value);
  }
  const response = await fetch(url, {
    headers: {
      "xi-api-key": apiKey,
    },
  });
  if (!response.ok) {
    const detail = await response.text();
    throw clientError(`ElevenLabs voices request failed (${response.status}): ${detail}`, 502);
  }
  return response.json();
}

function voiceIsLibraryLike(voice) {
  const sharing = voice?.sharing || {};
  return Boolean(sharing.enabled_in_library || sharing.public_owner_id || sharing.original_voice_id);
}

function voiceIsAllowedForFreeApi(voice, allowDefault = false) {
  const category = String(voice?.category || "").trim().toLowerCase();
  if (["cloned", "professional", "instant_voice_clone", "professional_voice_clone"].includes(category)) {
    return false;
  }
  if (voiceIsLibraryLike(voice)) return false;
  return category === "generated" || (allowDefault && category === "premade");
}

async function chooseAvailableVoiceId(env, exclude = new Set()) {
  const queries = [
    { voice_type: "non-community", page_size: "100" },
    { voice_type: "default", page_size: "100" },
    { page_size: "100" },
  ];

  for (const params of queries) {
    const data = await elevenLabsJson("/v2/voices", params, env);
    const voices = Array.isArray(data.voices) ? data.voices : [];
    const usable = voices.filter((voice) => {
      const voiceId = String(voice.voice_id || "").trim();
      if (!voiceId || exclude.has(voiceId)) return false;
      if (!voiceIsAllowedForFreeApi(voice, params.voice_type === "default")) return false;
      return true;
    });

    if (usable.length) {
      const priority = { generated: 0, premade: 1 };
      usable.sort((a, b) => (priority[a.category] ?? 9) - (priority[b.category] ?? 9));
      return usable[0].voice_id;
    }
  }

  throw clientError(
    "No API-usable ElevenLabs voice was found for this plan. Create a generated voice in ElevenLabs My Voices, or upgrade the account to use cloned/library voices through the API.",
    402,
  );
}

function shouldRetryWithAnotherVoice(error) {
  const message = String(error?.message || "");
  return ["paid_plan_required", "subscription_required", "ivc_not_permitted", "voice_not_found", "voice_not_allowed"].some((code) =>
    message.includes(code),
  );
}

async function buildRenderResponse(payload, env) {
  const duration = Number(payload.duration || 0);
  if (!Number.isFinite(duration)) throw clientError("duration must be a number.");
  const segments = buildSegments(Number(duration.toFixed(2)), payload);
  const voiceId = safeText(payload.voice_id, 160) || env.ELEVENLABS_VOICE_ID || "";
  const apiKey = env.ELEVENLABS_API_KEY || "";
  const script = segments.map((segment) => `[${segment.start.toFixed(2)}s - ${segment.end.toFixed(2)}s] ${segment.text}`).join("\n\n") + "\n";

  const baseResponse = { duration: Number(duration.toFixed(2)), segments, script };
  if (!apiKey) {
    const missing = [];
    if (!apiKey) missing.push("ELEVENLABS_API_KEY");
    return {
      ...baseResponse,
      status: "plan_ready",
      message: `Timed script created. Add ${missing.join(", ")} to Makers environment variables, then render again.`,
    };
  }

  let activeVoiceId = voiceId || await chooseAvailableVoiceId(env);
  const excludedVoiceIds = new Set([activeVoiceId]);

  for (let index = 0; index < segments.length; index += 1) {
    const segment = segments[index];
    const previousText = index > 0 ? segments[index - 1].text : "";
    const nextText = index < segments.length - 1 ? segments[index + 1].text : "";
    let audio;
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try {
        audio = await elevenLabsTts(segment.text, activeVoiceId, previousText, nextText, env);
        break;
      } catch (error) {
        if (!shouldRetryWithAnotherVoice(error) || attempt === 3) throw error;
        activeVoiceId = await chooseAvailableVoiceId(env, excludedVoiceIds);
        excludedVoiceIds.add(activeVoiceId);
      }
    }
    segment.audio_mime = "audio/mpeg";
    segment.audio_base64 = base64Encode(audio);
  }

  return {
    ...baseResponse,
    status: "complete",
    message: "Voice-over generated. Preview and export run in the browser.",
    segments,
  };
}

export async function onRequestPost(context) {
  try {
    const payload = await context.request.json();
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      throw clientError("Expected a JSON object.");
    }
    return json(await buildRenderResponse(payload, context.env || {}));
  } catch (error) {
    return json({ error: error.message || "Render failed." }, error.status || 500);
  }
}
