# AI assistant (Ask AI)

**Ask AI** answers questions in the console. It uses the AI provider your organization chooses and pays for. It is off until an owner or admin sets one.

> **Not in the console yet:** this version has the settings and the connection test. Asking questions follows; until then, saving a provider only stores it.

## Turn it on

Owners and admins (`assistant.manage`): **Settings → AI assistant**.

1. Pick a provider and paste its API key. For OpenAI, the key is all you need.
2. **Test connection** asks the provider one short question. Nothing is saved.
3. **Save**.

| Provider | Base URL | Model |
| --- | --- | --- |
| OpenAI (default) | leave empty | leave empty (`gpt-4o-mini`) |
| Azure OpenAI | `https://<resource>.openai.azure.com/openai/v1` | your deployment's name |
| OpenRouter | `https://openrouter.ai/api/v1` | e.g. `openai/gpt-4o-mini` |
| Ollama, vLLM (your own server) | `http://<server>:11434/v1` | a model that supports tool calls |

Any server with the OpenAI chat completions API works, as long as the model supports tool calls.

### Your own server

The control plane sends the requests, so by default the base URL must use `https` and lead to a public address. To use a server on a private address, or one without TLS, the operator lists its host:

```bash
ASSISTANT_ALLOWED_PRIVATE_HOSTS=ollama.internal,10.0.0.5
```

Requests do not use `HTTPS_PROXY`.

## How-to answers

Answers to "how do I…?" come from this documentation and the [contracts](../contracts/), which ship in the control-plane image. A keyword search picks the best few sections, and only those are sent to the provider.

## Key and data

- The API key is stored encrypted (`SECRETS_ENCRYPTION_KEY`) and never returned: the console shows its last 4 characters.
- A saved key is only sent to the server it was saved for. Pointing the base URL at another server asks for the key again.
- Questions, and the data needed to answer them, are sent to the provider. Run your own server if that data must stay in your network.

## Limits

| Setting | Default | |
| --- | --- | --- |
| `ASSISTANT_DAILY_TOKEN_BUDGET` | `1000000` | Tokens per organization and UTC day. Admins can set their own number in the console |
| `ASSISTANT_PROVIDER_TIMEOUT_SECONDS` | `45` | How long one request to the provider may take. "Test connection" waits 30 seconds at most |
| `ASSISTANT_ALLOWED_PRIVATE_HOSTS` | empty | Private hosts the base URL may use |

Set them in the platform `.env` (Compose), as variables with the same names in lower case (Ansible, which writes the `.env`) or in `config.extraEnv` (Helm).

"Test connection" asks the provider one tiny question. It does not count towards the budget.

## API

Prefix: `/api/v1/organizations/{organization_id}/assistant`

| Method | Path | Permission |
| --- | --- | --- |
| `GET` | `/status` | `assistant.use` |
| `GET` / `PUT` | `/settings` | `assistant.manage` |
| `POST` | `/settings/test` | `assistant.manage` |
