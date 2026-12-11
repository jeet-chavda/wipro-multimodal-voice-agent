# Wipro Multimodal Voice Agent

A local voice assistant that streams microphone audio and selected webcam frames to one Gemini Live session. Gemini interprets the video, carries conversational context, and generates streamed speech. Baseline and Optimized use the same native model and browser pipeline.

## Run locally

Use Python 3.12. From the project directory:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m backend
```

Open [the local app](http://127.0.0.1:8000), choose a configuration under **Settings**, then select **Start session**. Confirm the first-use media disclosure and allow microphone and camera permissions. The transcript shows the native live transcription for **You** and **Assistant**. Use the microphone and camera toggles during a session. **Stop** releases the devices and closes Gemini. The transcript stays in the tab until you start a new session or reload. **Diagnostics** contains the model, timing breakdown, video metrics, and offline connection check.

An ignored `.env` holds `GEMINI_API_KEY` and optional `GEMINI_MODEL` (default `gemini-4-live`). For a new checkout, create the file with `(umask 077 && cp -n .env.example .env)`, verify it with `git check-ignore .env`, and edit it locally. Use a free-tier Google AI Studio project with billing disabled. Google may use free-tier inputs and outputs to improve its products. Use consenting participants and nonsensitive scenes. The browser receives no key. [Google API key guide](https://aistudio.google.com/docs/api-key) · [Free-tier pricing](https://aistudio.google.com/docs/pricing#gemini-4-live)

## Verify and benchmark

```sh
.venv/bin/python -m pytest -q
node --test tests/*.test.cjs
.venv/bin/python -m pip check
.venv/bin/python -m backend.gemini_smoke --confirm-free-tier
```

Run live tests only when you intend to use the configured project's free quota. See [benchmark commands and recorded results](docs/benchmarks.md), the [architecture and live WebSocket protocol](docs/architecture.md), and [dependency licenses](THIRD_PARTY_LICENSES.md).

## Docker

Keep the published port on loopback. Mount the existing private `.env` as read-only.

```sh
docker build -t wipro-voice-agent .
docker run --rm --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:8000:8000 \
  --mount "type=bind,source=${PWD}/.env,target=/app/.env,readonly" \
  wipro-voice-agent
```

The Docker build context excludes `.env`, reports, Git, and the local virtual environment.
