# ntalkbot
ntalk chatbot powered by an LLM

## Configuration
ntalkbot reads configuration from a TOML file (for example, `config.toml`).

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
