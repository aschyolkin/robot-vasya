# Vasya Robot

[Русский](README.md)

Vasya is a voice assistant with an animated face. The client runs on an S905 TV box or a desktop computer, captures audio, shows the conversation state, and plays replies. The server recognizes speech, manages the conversation, calls configured tools, and synthesizes speech. The face also has a standalone demo.

## Architecture

The client and server communicate over WebSocket at `/xiaozhi/v1/`. The protocol implements a subset of XiaoZhi v1, with JSON control messages and one Opus packet per binary frame. Microphone audio is sampled at 16 kHz and replies at 24 kHz. The default frame duration is 60 ms. The server sends conversation state, subtitles, and animation cues to the client.

| Component | Purpose |
|---|---|
| [Client](client/README.md) | Pygame, Vasya E and classic faces, SDL and KMS, microphone capture and audio playback |
| [Server](server/README.md) | FastAPI, session management, ASR, LLM and TTS interfaces, tool registry and storage |
| [Protocol](protocol/README.md) | Message codec, audio format, states, scenarios and WebSocket simulator |
| [Jarvis Face](jarvis-face/README.md) | Standalone Pygame face module and demo |
| [n8n](n8n/README.md) | Workflow generator and exports, weather tool and webhook smoke test |

## Features

- Voice conversations with subtitles, expressions, and gestures. The client supports push-to-talk and hands-free mode with the wake name “Вася.” When barge-in is enabled, the speaker can interrupt a reply by talking.
- The default local server configuration uses mock ASR, LLM, and TTS providers. The documented TrueNAS configuration uses GigaAM, DeepSeek, and Silero TTS with RUAccent.
- Tools are exposed through a server-side registry. Device commands use MCP, and weather requests use a configured n8n workflow. Tool policies support confirmation and auditing.
- Conversation history and long-term memory can be enabled separately. PostgreSQL provides persistent storage.
- An optional camera works with the Vasya E face in server mode. The vision service lets the face track a person.

## Run locally

Install Python 3.10 or later and the system libopus library (`libopus0` on Debian). Run these commands from the repository root.

```sh
python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt
```

Set your own `VASYA_AUTH_TOKEN` in the environment and start the server. The default mock providers are sufficient for a local smoke test.

```sh
.venv/bin/python -m server.api.main --host 127.0.0.1 --port 8000
```

Set the same token in a second terminal and run a full conversation scenario without a TV box.

```sh
curl -fsS http://127.0.0.1:8000/health/ready
.venv/bin/python -m protocol.simulator client ws://127.0.0.1:8000/xiaozhi/v1/ \
  tests/fixtures/protocol/scenarios/full_cycle.json --token "$VASYA_AUTH_TOKEN"
```

Run the face demo in a graphical session. It can run independently of the server.

```sh
.venv/bin/pip install pygame
.venv/bin/python client/src/main.py --windowed --face e --demo --once
```

See the [configuration template](server/.env.example) for server environment variables. The [client guide](client/README.md) covers microphone, speaker, and startup configuration. The [server guide](server/README.md) covers providers, TrueNAS, and the vision service.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m unittest discover -s server/tests -t .
.venv/bin/pip install pygame pytest
(cd client && ../.venv/bin/python -m pytest tests)
python3 -m unittest discover -s n8n/tests -t .
```

The n8n Code node tests require Node.js. For tests with a real PostgreSQL instance, set `VASYA_TEST_PG_DSN`. The WebSocket scenario covers message exchange. Microphone, speaker, KMS, camera, and echo cancellation checks require the target hardware.

## Limitations

- Device connections require a configured token. The local launch binds to loopback. For LAN access, configure the firewall and keep the service off the public internet.
- Live speech recognition, dialogue generation, and speech synthesis require provider configuration. If history is enabled without PostgreSQL, records are held in process memory.
- Hands-free mode streams audio from the open microphone to the server. Barge-in requires echo cancellation. On the TV box, verify this mode separately using a compatible headset or speakerphone.
- Audio playback in server mode requires `--speaker` or `VASYA_AUDIO_PLAYBACK` on the client. The client can animate the mouth from incoming audio packets without playing them.
