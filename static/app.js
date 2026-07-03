const form = document.querySelector("#renderForm");
const videoInput = document.querySelector("#videoInput");
const sourceVideo = document.querySelector("#sourceVideo");
const outputVideo = document.querySelector("#outputVideo");
const outputShell = document.querySelector("#outputShell");
const emptyOutput = document.querySelector("#emptyOutput");
const fileName = document.querySelector("#fileName");
const fileMeta = document.querySelector("#fileMeta");
const sourceDuration = document.querySelector("#sourceDuration");
const renderButton = document.querySelector("#renderButton");
const renderState = document.querySelector("#renderState");
const statusCopy = document.querySelector("#statusCopy");
const steps = Array.from(document.querySelectorAll("#steps li"));
const timeline = document.querySelector("#timeline");
const segmentCount = document.querySelector("#segmentCount");
const systemStatus = document.querySelector("#systemStatus");
const voiceIdInput = document.querySelector("#voiceId");
const downloadActions = document.querySelector("#downloadActions");

let sourceObjectUrl = null;
let progressTimer = null;
let syncTimer = null;
let renderedResult = null;
let audioSegments = [];
let generatedUrls = [];
let exportUrl = null;
let activeApiBase = null;
const API_BASES = ["/api", "/edge-api"];

function formatTime(seconds) {
  if (!Number.isFinite(seconds)) return "0:00";
  const minutes = Math.floor(seconds / 60);
  const remaining = Math.max(0, Math.round(seconds - minutes * 60));
  return `${minutes}:${String(remaining).padStart(2, "0")}`;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function setSystemStatus(config) {
  const missing = [];
  if (!config.elevenlabsConfigured) missing.push("ElevenLabs key");
  if (!config.voiceConfigured) missing.push("voice ID");

  const dotClass = missing.length ? "warn" : "";
  const runtime = config.mode === "local" ? "Local" : "EdgeOne";
  systemStatus.innerHTML = `
    <span class="dot ${dotClass}"></span>
    <span>${missing.length ? `Missing ${missing.join(", ")}` : `${runtime} ready`}</span>
  `;

  if (config.voiceId && voiceIdInput) {
    voiceIdInput.placeholder = config.voiceId;
  }
}

function setStep(index) {
  steps.forEach((step, stepIndex) => {
    step.classList.toggle("done", stepIndex < index);
    step.classList.toggle("active", stepIndex === index);
  });
}

function markAllStepsDone() {
  steps.forEach((step) => {
    step.classList.add("done");
    step.classList.remove("active");
  });
}

function setState(title, copy, stepIndex = 0) {
  renderState.querySelector("h2").textContent = title;
  statusCopy.textContent = copy;
  setStep(stepIndex);
}

function startProgressLoop() {
  const states = [
    ["Planning", "Writing a short high-level narration plan.", 0],
    ["Generating", "Sending timed segments to ElevenLabs.", 1],
    ["Syncing", "Preparing browser playback timing.", 2],
    ["Ready", "Building the preview controls.", 3],
  ];
  let index = 0;
  setState(...states[index]);
  progressTimer = window.setInterval(() => {
    index = Math.min(index + 1, states.length - 1);
    setState(...states[index]);
  }, 4500);
}

function stopProgressLoop() {
  if (progressTimer) {
    window.clearInterval(progressTimer);
    progressTimer = null;
  }
}

function renderTimeline(segments, duration) {
  segmentCount.textContent = String(segments.length);
  if (!segments.length) {
    timeline.innerHTML = `<div class="placeholder">Segments will appear after render.</div>`;
    return;
  }

  timeline.innerHTML = segments
    .map((segment) => {
      const span = Math.max(0.1, segment.end - segment.start);
      const width = Math.max(6, Math.min(100, (span / duration) * 100));
      const audio = segment.audio_seconds ? ` · audio ${segment.audio_seconds}s` : "";
      const tempo = segment.tempo && segment.tempo !== 1 ? ` · ${segment.tempo}x` : "";
      return `
        <article class="segment">
          <div class="segment-meta">
            <span>${formatTime(segment.start)} - ${formatTime(segment.end)}</span>
            <span>${segment.estimated_words} words${audio}${tempo}</span>
          </div>
          <div class="bar-track"><div class="bar-fill" style="width:${width}%"></div></div>
          <p>${escapeHtml(segment.text)}</p>
        </article>
      `;
    })
    .join("");
}

function base64ToBlob(base64, mimeType) {
  const binary = atob(base64);
  const chunks = [];
  const chunkSize = 8192;
  for (let offset = 0; offset < binary.length; offset += chunkSize) {
    const slice = binary.slice(offset, offset + chunkSize);
    const bytes = new Uint8Array(slice.length);
    for (let index = 0; index < slice.length; index += 1) {
      bytes[index] = slice.charCodeAt(index);
    }
    chunks.push(bytes);
  }
  return new Blob(chunks, { type: mimeType });
}

function trackUrl(url) {
  generatedUrls.push(url);
  return url;
}

function cleanupGeneratedUrls() {
  for (const url of generatedUrls) {
    URL.revokeObjectURL(url);
  }
  generatedUrls = [];
  if (exportUrl) {
    URL.revokeObjectURL(exportUrl);
    exportUrl = null;
  }
}

async function waitForMetadata(media) {
  if (Number.isFinite(media.duration) && media.duration > 0) {
    return;
  }
  await new Promise((resolve, reject) => {
    const cleanup = () => {
      media.removeEventListener("loadedmetadata", onLoad);
      media.removeEventListener("error", onError);
    };
    const onLoad = () => {
      cleanup();
      resolve();
    };
    const onError = () => {
      cleanup();
      reject(new Error("Could not read video metadata."));
    };
    media.addEventListener("loadedmetadata", onLoad, { once: true });
    media.addEventListener("error", onError, { once: true });
  });
}

async function loadAudioMetadata(audio) {
  if (Number.isFinite(audio.duration) && audio.duration > 0) return;
  await new Promise((resolve) => {
    const finish = () => {
      audio.removeEventListener("loadedmetadata", finish);
      audio.removeEventListener("error", finish);
      resolve();
    };
    audio.addEventListener("loadedmetadata", finish, { once: true });
    audio.addEventListener("error", finish, { once: true });
    audio.load();
    window.setTimeout(finish, 5000);
  });
}

async function prepareAudioSegments(segments) {
  stopPreviewAudio(true);
  audioSegments = [];

  const prepared = [];
  for (const segment of segments) {
    if (!segment.audio_base64) {
      prepared.push(segment);
      continue;
    }

    const mime = segment.audio_mime || "audio/mpeg";
    const blob = base64ToBlob(segment.audio_base64, mime);
    const audioUrl = trackUrl(URL.createObjectURL(blob));
    const audioEl = new Audio(audioUrl);
    audioEl.preload = "auto";
    await loadAudioMetadata(audioEl);

    const maxSeconds = Math.max(0.6, segment.target_seconds - 0.15);
    const actualSeconds = Number.isFinite(audioEl.duration) ? audioEl.duration : null;
    const tempo = actualSeconds && actualSeconds > maxSeconds ? Math.min(1.8, Math.max(1, actualSeconds / maxSeconds)) : 1;
    audioEl.playbackRate = tempo;

    prepared.push({
      ...segment,
      audioUrl,
      audioEl,
      audio_seconds: actualSeconds ? Number(actualSeconds.toFixed(2)) : null,
      tempo: Number(tempo.toFixed(3)),
    });
  }

  audioSegments = prepared;
  return prepared;
}

function stopPreviewAudio(reset = false) {
  if (syncTimer) {
    window.clearInterval(syncTimer);
    syncTimer = null;
  }
  for (const segment of audioSegments) {
    if (!segment.audioEl) continue;
    segment.audioEl.pause();
    if (reset) {
      segment.audioEl.currentTime = 0;
    }
  }
}

function updatePreviewSync() {
  if (!audioSegments.length || outputVideo.paused || outputVideo.ended) return;

  const time = outputVideo.currentTime;
  for (const segment of audioSegments) {
    const audio = segment.audioEl;
    if (!audio) continue;

    const mediaEnd = segment.start + (segment.audio_seconds || segment.target_seconds) / (segment.tempo || 1);
    const active = time >= segment.start && time <= mediaEnd + 0.12;

    if (!active) {
      if (!audio.paused) audio.pause();
      if (time < segment.start) audio.currentTime = 0;
      continue;
    }

    const expected = Math.max(0, (time - segment.start) * (segment.tempo || 1));
    if (Math.abs(audio.currentTime - expected) > 0.25) {
      audio.currentTime = Math.min(expected, Math.max(0, (segment.audio_seconds || expected) - 0.05));
    }

    if (audio.paused) {
      audio.play().catch(() => {});
    }
  }
}

function bindOutputSync() {
  outputVideo.onplay = () => {
    updatePreviewSync();
    syncTimer = window.setInterval(updatePreviewSync, 120);
  };
  outputVideo.onpause = () => stopPreviewAudio();
  outputVideo.onended = () => stopPreviewAudio(true);
  outputVideo.onseeking = () => stopPreviewAudio(true);
  outputVideo.onseeked = () => updatePreviewSync();
}

function buildScript(result) {
  if (result.script) return result.script;
  return (result.segments || [])
    .map((segment) => `[${segment.start.toFixed(2)}s - ${segment.end.toFixed(2)}s] ${segment.text}`)
    .join("\n\n");
}

function resultWithoutAudio(result) {
  return {
    ...result,
    segments: (result.segments || []).map(({ audio_base64, audioEl, audioUrl, ...segment }) => segment),
  };
}

function blobDownload(name, type, content) {
  return trackUrl(URL.createObjectURL(new Blob([content], { type })));
}

function setDownloads(result) {
  const scriptUrl = blobDownload("voiceover-script.txt", "text/plain", buildScript(result));
  const planUrl = blobDownload("voiceover-plan.json", "application/json", `${JSON.stringify(resultWithoutAudio(result), null, 2)}\n`);
  const hasAudio = (result.segments || []).some((segment) => segment.audio_base64);

  downloadActions.innerHTML = `
    ${hasAudio ? '<button type="button" class="secondary-button" id="exportButton">Export WebM</button>' : ""}
    <a href="${scriptUrl}" download="voiceover-script.txt">Script</a>
    <a href="${planUrl}" download="voiceover-plan.json">Plan</a>
  `;

  const exportButton = document.querySelector("#exportButton");
  if (exportButton) {
    exportButton.addEventListener("click", exportSyncedWebM);
  }
}

function collectPayload() {
  const data = new FormData(form);
  const payload = {
    duration: sourceVideo.duration,
    source_name: videoInput.files?.[0]?.name || "",
    source_size: videoInput.files?.[0]?.size || 0,
  };

  for (const [key, value] of data.entries()) {
    if (key === "video") continue;
    payload[key] = typeof value === "string" ? value : "";
  }

  return payload;
}

function getSupportedRecorderMime() {
  const candidates = ["video/webm;codecs=vp9,opus", "video/webm;codecs=vp8,opus", "video/webm"];
  return candidates.find((candidate) => MediaRecorder.isTypeSupported(candidate)) || "";
}

async function decodeAudioForExport(audioContext, segment) {
  if (!segment.audioUrl) return null;
  const response = await fetch(segment.audioUrl);
  const buffer = await response.arrayBuffer();
  return audioContext.decodeAudioData(buffer);
}

async function exportSyncedWebM() {
  if (!sourceObjectUrl || !renderedResult || !audioSegments.some((segment) => segment.audioUrl)) {
    setState("Nothing to export", "Generate a voice-over before exporting.", 0);
    return;
  }

  if (!window.MediaRecorder) {
    setState("Export unavailable", "This browser does not support MediaRecorder.", 3);
    return;
  }

  const mimeType = getSupportedRecorderMime();
  if (!mimeType) {
    setState("Export unavailable", "This browser cannot record WebM video.", 3);
    return;
  }

  const exportButton = document.querySelector("#exportButton");
  if (exportButton) exportButton.disabled = true;
  setState("Exporting", "Recording the synced video in this browser.", 3);

  const video = document.createElement("video");
  video.src = sourceObjectUrl;
  video.playsInline = true;
  video.currentTime = 0;
  video.preload = "auto";
  await waitForMetadata(video);

  const canvas = document.createElement("canvas");
  const maxWidth = 1920;
  const scale = video.videoWidth > maxWidth ? maxWidth / video.videoWidth : 1;
  canvas.width = Math.max(2, Math.round((video.videoWidth || 1280) * scale));
  canvas.height = Math.max(2, Math.round((video.videoHeight || 720) * scale));
  const context = canvas.getContext("2d", { alpha: false });

  const audioContext = new AudioContext();
  const destination = audioContext.createMediaStreamDestination();

  try {
    const sourceAudio = audioContext.createMediaElementSource(video);
    const sourceGain = audioContext.createGain();
    sourceGain.gain.value = 0.16;
    sourceAudio.connect(sourceGain).connect(destination);
  } catch {
    // Some browser/video combinations expose no source audio. Voice-over export still works.
  }

  const videoStream = canvas.captureStream(30);
  const mixedStream = new MediaStream([...videoStream.getVideoTracks(), ...destination.stream.getAudioTracks()]);
  const recorder = new MediaRecorder(mixedStream, { mimeType });
  const chunks = [];

  recorder.ondataavailable = (event) => {
    if (event.data.size) chunks.push(event.data);
  };

  const stopped = new Promise((resolve) => {
    recorder.onstop = resolve;
  });

  const decodedSegments = [];
  for (const segment of audioSegments) {
    const buffer = await decodeAudioForExport(audioContext, segment);
    if (buffer) decodedSegments.push({ segment, buffer });
  }

  await audioContext.resume();
  recorder.start(1000);
  await video.play();

  const startAt = audioContext.currentTime;
  for (const { segment, buffer } of decodedSegments) {
    const source = audioContext.createBufferSource();
    const gain = audioContext.createGain();
    source.buffer = buffer;
    source.playbackRate.value = segment.tempo || 1;
    gain.gain.value = 1;
    source.connect(gain).connect(destination);
    source.start(startAt + segment.start);
  }

  function drawFrame() {
    if (!video.paused && !video.ended) {
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      requestAnimationFrame(drawFrame);
    }
  }

  drawFrame();

  await new Promise((resolve) => {
    video.addEventListener("ended", resolve, { once: true });
  });

  recorder.stop();
  await stopped;
  await audioContext.close();

  const blob = new Blob(chunks, { type: mimeType });
  if (exportUrl) URL.revokeObjectURL(exportUrl);
  exportUrl = URL.createObjectURL(blob);

  const existing = document.querySelector("#webmDownload");
  if (existing) existing.remove();
  const link = document.createElement("a");
  link.id = "webmDownload";
  link.href = exportUrl;
  link.download = "voiceover-video.webm";
  link.textContent = "WebM";
  downloadActions.prepend(link);

  markAllStepsDone();
  setState("Export ready", "Download the WebM from the output actions.", 3);
  if (exportButton) exportButton.disabled = false;
}

async function loadConfig() {
  try {
    const config = await fetchApi("/config", {}, "config");
    setSystemStatus(config);
  } catch {
    systemStatus.innerHTML = `<span class="dot bad"></span><span>Server unavailable</span>`;
  }
}

async function fetchApi(path, options, label) {
  const bases = activeApiBase
    ? [activeApiBase, ...API_BASES.filter((base) => base !== activeApiBase)]
    : API_BASES;
  let lastError = null;

  for (const base of bases) {
    try {
      const response = await fetch(`${base}${path}`, options);
      const result = await readJsonResponse(response, label);
      if (!response.ok) {
        const message = result.error || `${label} failed.`;
        if (response.status === 404 && /not found/i.test(message)) {
          lastError = new Error(message);
          continue;
        }
        throw new Error(message);
      }
      activeApiBase = base;
      return result;
    } catch (error) {
      lastError = error;
      if (/not found/i.test(error.message) || /returned HTML/i.test(error.message)) {
        continue;
      }
      throw error;
    }
  }

  throw lastError || new Error(`${label} API is unavailable.`);
}

async function readJsonResponse(response, label) {
  const text = await response.text();
  const contentType = response.headers.get("content-type") || "";

  try {
    return JSON.parse(text);
  } catch {
    // Continue below with a clearer diagnostic.
  }

  if (!contentType.includes("application/json")) {
    const startsWithHtml = text.trimStart().startsWith("<");
    if (startsWithHtml) {
      throw new Error(`The ${label} API returned HTML instead of JSON. Check that EdgeOne Cloud Functions are enabled and redeploy the latest GitHub commit.`);
    }
    const snippet = text.trim().slice(0, 220);
    throw new Error(`The ${label} API returned ${contentType || "an unknown content type"}: ${snippet || "empty response"}`);
  }

  throw new Error(`The ${label} API returned invalid JSON.`);
}

videoInput.addEventListener("change", () => {
  const file = videoInput.files?.[0];
  if (!file) return;

  stopPreviewAudio(true);
  cleanupGeneratedUrls();

  if (sourceObjectUrl) {
    URL.revokeObjectURL(sourceObjectUrl);
  }
  sourceObjectUrl = URL.createObjectURL(file);
  sourceVideo.src = sourceObjectUrl;
  fileName.textContent = file.name;
  fileMeta.textContent = `${(file.size / (1024 * 1024)).toFixed(1)} MB`;
  sourceDuration.textContent = "Reading duration";
  outputShell.classList.remove("has-output");
  outputVideo.removeAttribute("src");
  outputVideo.load();
  emptyOutput.textContent = "Generated preview appears here.";
  downloadActions.innerHTML = "";
  renderedResult = null;
  audioSegments = [];
});

sourceVideo.addEventListener("loadedmetadata", () => {
  sourceDuration.textContent = formatTime(sourceVideo.duration);
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = videoInput.files?.[0];
  if (!file) {
    setState("Missing video", "Choose a source video before generating.", 0);
    return;
  }

  renderButton.disabled = true;
  renderButton.querySelector("span:last-child").textContent = "Generating";
  stopPreviewAudio(true);
  cleanupGeneratedUrls();
  downloadActions.innerHTML = "";
  outputShell.classList.remove("has-output");
  emptyOutput.textContent = "Generating voice-over.";
  startProgressLoop();

  try {
    await waitForMetadata(sourceVideo);
    const result = await fetchApi("/render", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(collectPayload()),
    }, "render");

    stopProgressLoop();
    renderedResult = result;
    const preparedSegments = await prepareAudioSegments(result.segments || []);
    renderedResult.segments = preparedSegments;
    renderTimeline(preparedSegments, result.duration || sourceVideo.duration || 1);
    setDownloads(renderedResult);

    if (preparedSegments.some((segment) => segment.audioEl)) {
      outputVideo.src = sourceObjectUrl;
      outputVideo.volume = 0.16;
      outputVideo.currentTime = 0;
      outputShell.classList.add("has-output");
      bindOutputSync();
      setState("Preview ready", result.message || "Voice-over generated and synced.", 2);
      setStep(3);
    } else {
      emptyOutput.textContent = "Timed script ready. Add ElevenLabs config and generate again.";
      setState("Plan ready", result.message || "Timed script created.", 0);
    }
  } catch (error) {
    stopProgressLoop();
    setState("Render failed", error.message, 0);
    emptyOutput.textContent = "Render failed.";
  } finally {
    renderButton.disabled = false;
    renderButton.querySelector("span:last-child").textContent = "Generate voice-over";
  }
});

loadConfig();
