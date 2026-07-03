# Voice-over Demo

A deployable EdgeOne Makers app for turning a video into a professional high-level voice-over using ElevenLabs. The browser keeps the source video local, a Cloud Function generates the timed narration audio, and the browser plays or exports the synced result.

## Setup

```bash
cd voice-over-demo
cp .env.example .env
```

Edit `.env` and add:

```bash
ELEVENLABS_API_KEY=your_key_here
```

Install FFmpeg if needed, then run:

```bash
python3 server.py
```

Open:

```text
http://127.0.0.1:8787
```

## Deploy to EdgeOne Makers

This project includes:

- `edgeone.json` for Makers build/runtime settings
- `cloud-functions/api/render.py` for ElevenLabs narration generation
- `cloud-functions/api/config.py` for runtime status
- `scripts/build.mjs` to create the `dist/` deploy artifact

In the Tencent Cloud EdgeOne Makers console:

1. Create or import a project from your GitHub repo.
2. Set environment variables: `ELEVENLABS_API_KEY`, and optionally `ELEVENLABS_MODEL_ID`.
3. Keep the build settings from `edgeone.json`: build command `npm run build`, output directory `dist`.
4. Deploy.

For direct CLI deployment:

```bash
npm install
npm run build
edgeone pages deploy
```

## How It Works

1. Upload a video.
2. Add a short project brief and optional high-level beats.
3. The app sends only duration, brief, and timing context to `/api/render`.
4. The Cloud Function creates a concise narration plan and calls ElevenLabs Text to Speech.
5. The browser syncs the returned audio with the local video and can export a WebM.

If the ElevenLabs key is missing, the app still creates the timed script plan so you can review timing before generating audio.

Free ElevenLabs accounts cannot use public Voice Library voices or instant cloned voices through the API. The app asks ElevenLabs for an API-usable generated voice in your account automatically. If none exists, create a generated voice in ElevenLabs My Voices or upgrade the account.

## Notes

- With only an ElevenLabs key, the app cannot truly understand raw video pixels. For best results, provide a one-paragraph brief or high-level beats describing what happens in the video.
- EdgeOne Cloud Functions have request-size and execution-time limits, so deployed mode does not upload full videos to the server. Video preview/export runs in the browser.
- Deployed mode exports WebM through the browser `MediaRecorder` API. The original local Python server path still supports FFmpeg MP4 rendering for local experiments.
- Generated local outputs are stored under `runs/` and ignored by git.
- The ElevenLabs Text to Speech endpoint used by this app is the official convert endpoint: https://elevenlabs.io/docs/api-reference/text-to-speech/convert
- EdgeOne Makers deployment docs: https://pages.edgeone.ai/document/edgeone-cli
- EdgeOne Cloud Functions Python docs: https://pages.edgeone.ai/document/python
