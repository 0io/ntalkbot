# ntalkbot
ntalk chatbot powered by an LLM

## Installation
1. Ensure you have Python 3.9+ available.
2. Clone this repository.
3. Install dependencies (editable install recommended for development):

   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```

## Prerequisites for ntalk
- The `ntalk` binary must be installed and available on your `PATH`.
  - On many systems, it ships with `talk`/`ntalk` packages.
- The host you want to connect to must be reachable and running a talk daemon.
- An OpenAI API key is required for the LLM-backed responses.

## Starting an ntalk session
1. Open or accept an ntalk connection in another terminal (for example, `ntalk user@host`).
2. Start `ntalkbot` from the terminal where you want the bot to run. By default it
   launches `ntalk` as a subprocess (the same binary used for manual sessions).
3. Once the connection is established, `ntalkbot` will read incoming text, batch it,
   and respond through the same session.

## Configuration
ntalkbot reads configuration from a TOML file (for example, `config.toml`).

### Example config file
```toml
openai_api_key = "sk-your-api-key"
system_prompt_file = "prompts/system.txt"
typing_speed_chars_per_sec = 25.0
flush_interval_seconds = 1.5
```

### Required fields
```toml
openai_api_key = "sk-..."
system_prompt_file = "prompts/system.txt"
typing_speed_chars_per_sec = 25.0
flush_interval_seconds = 1.5
```

### Field descriptions
- `openai_api_key` (string): OpenAI API key.
- `system_prompt_file` (string path): Path to the system prompt file.
- `typing_speed_chars_per_sec` (number): Simulated typing speed.
- `flush_interval_seconds` (number): How often new ntalk text is sent to the LLM.

### Resolution precedence
1. Defaults for optional values (if any).
2. Values from the config file.
3. CLI overrides.

If a CLI `system_prompt_file` is provided, it always overrides the config file value.

## CLI usage
Example using a system prompt file and an initial user prompt:

```bash
ntalkbot \
  --config config.toml \
  --system-prompt-file prompts/system.txt \
  --initial-user-prompt "Hello! You are now connected to ntalk."
```

## Troubleshooting
### Connectivity issues
- **`ntalk: connection failed` or immediate disconnects**: Confirm the target host is
  reachable, the talk daemon is running, and firewall rules allow incoming talk
  connections.
- **LLM responses never arrive**: Verify outbound network access and that the OpenAI
  API key is valid and has sufficient quota.

### Configuration errors
- **`Config file not found`**: Ensure `--config` points to an existing TOML file.
- **`Missing required config values`**: Add all required keys shown in the error.
- **`must be a non-empty string` / `must be a number`**: Check the value types and
  remove quotes from numeric fields (e.g., `25.0` not `"25.0"`).
