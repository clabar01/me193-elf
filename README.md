# me193-elf

ME193 final project: an AI elf running on an Arduino Uno Q. It listens for MQTT commands and responds using a small local LLM.

## Overview

- **Hardware:** Arduino Uno Q
- **Messaging:** MQTT, for sending commands to the elf
- **Brain:** A small on-device LLM (GGUF model)

## Setup

1. Create a virtual environment: `python3 -m venv .venv && source .venv/bin/activate`
2. Put the GGUF model file in `models/`. Model files are not tracked in git.

