# Dalston

Self-hosted speech-to-text server with OpenAI- and ElevenLabs-compatible APIs.

This package is the server. Most people want the command-line tool, which
installs and starts the server for you:

```bash
pip install "dalston-cli[local]"
dalston transcribe meeting.wav
```

To install only the server with the local (single-process, CPU) engine:

```bash
pip install "dalston[lite]"
```

Documentation, the Docker image and the full distributed deployment are in the
repository: <https://github.com/ssarunic/dalston>.

Licensed under Apache-2.0.
