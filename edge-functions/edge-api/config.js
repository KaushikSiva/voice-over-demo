function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
    },
  });
}

export function onRequestGet(context) {
  const env = context.env || {};
  return json({
    mode: "edgeone-edge",
    ffmpeg: false,
    ffprobe: false,
    elevenlabsConfigured: Boolean(env.ELEVENLABS_API_KEY),
    voiceConfigured: Boolean(env.ELEVENLABS_VOICE_ID),
    voiceId: env.ELEVENLABS_VOICE_ID || "",
    modelId: env.ELEVENLABS_MODEL_ID || "eleven_multilingual_v2",
    maxUploadMb: 0,
    serverlessVideoUpload: false,
  });
}
