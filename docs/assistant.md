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

## Use it

Click **Ask AI** at the top of any page. It knows which page you have open, so "why is this device offline?" works on a device's page. Under each answer it says what it looked at, and links lead to console pages and the documentation. The clock icon opens your earlier chats.

The button is hidden while the assistant is off, except for owners and admins, who are taken to the settings.

## What it can answer

It answers as the signed-in user: it sees what that member's role and device groups allow, and nothing more. It only reads.

| Topic | Examples |
| --- | --- |
| Fleet | How many devices are online? Which devices have CPU over 80%? When was `pump-4` offline this week? |
| Software | What runs on `pump-4`? Why did the last deployment fail? |
| Alerts | What is firing now? What does the rule "High CPU" check? |
| Organization | Who are the admins? What can my role do? Who changed the rules yesterday (owners and admins)? |
| How-to | How do I connect a device? |

It has no access to: the device terminal, SSH users, Wi-Fi, passwords, tokens and keys, device logs, notification addresses, or a deployment's settings and environment variables.

## How-to answers

Answers to "how do I…?" come from this documentation and the [contracts](../contracts/), which ship in the control-plane image. A keyword search picks the best few sections, and only those are sent to the provider.

## Key and data

- The API key is stored encrypted (`SECRETS_ENCRYPTION_KEY`) and never returned: the console shows its last 4 characters.
- A saved key is only sent to the server it was saved for. Pointing the base URL at another server asks for the key again.
- Conversations are private: other members, owners included, cannot open them. They are deleted 30 days after the last message (`ASSISTANT_RETENTION_DAYS`).
- Questions, and the data needed to answer them, are sent to the provider. Run your own server if that data must stay in your network.

## Limits

| Setting | Default | |
| --- | --- | --- |
| `ASSISTANT_DAILY_TOKEN_BUDGET` | `1000000` | Tokens per organization and UTC day. Admins can set their own number in the console |
| `ASSISTANT_RATE_LIMIT_PER_MINUTE` | `10` | Questions per member |
| `ASSISTANT_RETENTION_DAYS` | `30` | Conversations without a new message for this long are deleted |
| `ASSISTANT_PROVIDER_TIMEOUT_SECONDS` | `45` | How long one request to the provider may take. "Test connection" waits 30 seconds at most |
| `ASSISTANT_ALLOWED_PRIVATE_HOSTS` | empty | Private hosts the base URL may use |

One question may use 10 tool calls and take 60 seconds. A list in an answer covers at most 25 rows, with the total.

Set them in the platform `.env` (Compose), as variables with the same names in lower case (Ansible, which writes the `.env`) or in `config.extraEnv` (Helm).

"Test connection" asks the provider one tiny question. It does not count towards the budget.

## API

Prefix: `/api/v1/organizations/{organization_id}/assistant`

| Method | Path | Permission |
| --- | --- | --- |
| `GET` | `/status` | `assistant.use` |
| `GET` / `PUT` | `/settings` | `assistant.manage` |
| `POST` | `/settings/test` | `assistant.manage` |
| `GET` / `POST` | `/conversations` | `assistant.use` |
| `GET` / `DELETE` | `/conversations/{id}` | `assistant.use`, own conversations only |
| `POST` | `/conversations/{id}/messages` | `assistant.use`, own conversations only |

`POST …/messages` takes `{"content": "…"}` and returns when the answer is ready. A question that fails is not kept. Errors: `429 rate_limited`, `429 assistant_budget_exhausted`, `409 assistant_busy` (the previous question is still being answered), `409 assistant_not_available`, `429 assistant_overloaded`, and `424 assistant_provider_*` when the AI provider fails (424, so it does not count as a control plane error).
