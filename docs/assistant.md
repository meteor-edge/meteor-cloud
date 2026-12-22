# Meteora, the AI assistant

**Meteora** is the AI assistant in the console. It answers questions and prepares changes for you to confirm. It uses the AI provider your organization chooses and pays for. It is off until an owner or admin sets one.

## Turn it on

Owners and admins (`assistant.manage`): **Settings → AI assistant**.

1. Pick a provider and paste its API key. For OpenAI, the key is all you need.
2. **Test connection** asks the provider one short question. Nothing is saved.
3. **Save**. The saved settings are tested right away: **Connected** appears here and in Meteora when the provider answers.

**Not connected** means that the last request to the provider failed. The error is shown under the question or by **Test connection**.

| Provider | Base URL | Model |
| --- | --- | --- |
| OpenAI (default) | filled in | filled in (`gpt-4o-mini`) |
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

Click **Ask Meteora** at the top of any page. A new chat offers example questions: click one to ask it. It knows which page you have open, so "why is this device offline?" works on a device's page. Under each answer it says what it looked at, and links lead to console pages and the documentation. The clock icon opens your earlier chats.

The button is hidden while the assistant is off, except for owners and admins, who are taken to the settings.

## What it can answer

It answers as the signed-in user: it sees what that member's role and device groups allow, and nothing more. Reading needs no confirmation.

| Topic | Examples |
| --- | --- |
| Fleet | How many devices do we have? Which devices have CPU over 80%? When was `pump-4` offline this week? |
| Software | What runs on `pump-4`? Why did the last deployment fail? |
| Alerts | What is firing now? What does the rule "High CPU" check? |
| Organization | Who are the admins? What can my role do? Who changed the rules yesterday (owners and admins)? |
| How-to | How do I add a device? How do I create an artifact? How do I deploy software to my devices? |

It has no access to: the device terminal, SSH users, Wi-Fi, passwords, tokens and keys, device logs, notification addresses, or the values of a deployment's settings, environment variables and secrets.

## What it can change

Ask for a change in your own words: "Warn the Ops channel when a Berlin device is over 85% CPU for 10 minutes". The answer comes with a card that lists what will happen. **Nothing runs until you click Confirm.** Answering "yes" in the chat does not confirm.

| Topic | Changes | Needs |
| --- | --- | --- |
| Rules | Create a rule on device metrics or for offline devices, change it, turn it on or off | `rule.create`, `rule.update` |
| Alerts | Acknowledge alerts, silence them for a time, end a silence | `alert.acknowledge`, `alert.silence` |
| Devices | Rename, change the type or labels, move up to 25 devices to a group, disable or enable | `device.update` |
| Device groups | Create, rename, describe | `device_group.create`, `device_group.update` |
| New devices | Create or revoke a registration token, let waiting devices join or reject them | `device.create` |
| Members | Add someone who already has an account, change a role or the device groups | `member.invite`, `member.update` |
| Teams | Create, rename, describe, add and remove members | `team.create`, `team.update` |
| On a device | Reboot, shut down | `device.reboot` |
| | Update the agent, restart one of its modules, run diagnostics | `device.update_agent` |
| | Restart, stop or start an app | `software.manage` |
| Deployments | Install an artifact version on devices, groups or device types: all at once, in batches or in growing steps | `deployment.create` |
| | Cancel, pause, resume, retry failed devices, roll back | `deployment.cancel`, `deployment.create`, `deployment.rollback` |
| Delete | A rule, a device, an empty device group, a team | the `.delete` permission of each |

- A confirmed change runs with the rights the member has at that moment. If it is no longer possible, the card says why.
- A card is valid for 10 minutes, works once, and only for the person who asked.
- Every confirmed change is in the [audit log](audit-log.md) under the member's name, with `"via": "assistant"`.
- Risky changes, such as a shutdown or a delete, have a red card.
- The card of a new deployment lists the version each device has now and the devices left out. If that changes before you confirm, nothing runs.
- Without a version, the newest one made for the device types of these devices is taken.
- Devices that run the artifact with their own settings or secrets keep them. The card, and so the AI provider, gets their names, not their values. When these differ between devices, each needs its own deployment. New settings, secret values and public addresses are given on the Deployments page.
- Orders to a device wait until it is in contact, as when given on its page. The card says when the device is not online.
- The secret of a new registration token is shown once, to you. It is not stored in the chat, and the AI provider never gets it.
- People without an account are added on the Members page, where they get a first password.
- Rules on application data are made in the rule editor.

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
| `POST` | `/actions/{id}/confirm`, `/actions/{id}/cancel` | `assistant.use` and what the change needs, own proposals only |

An answer lists its proposals in `actions`. Confirming returns the proposal with `status` `done` or `failed` (and `error`). Errors: `409 action_expired`, `409 action_decided`.

`POST …/messages` takes `{"content": "…"}` and returns when the answer is ready. A question that fails is not kept. Errors: `429 rate_limited`, `429 assistant_budget_exhausted`, `409 assistant_busy` (the previous question is still being answered), `409 assistant_not_available`, `429 assistant_overloaded`, and `424 assistant_provider_*` when the AI provider fails (424, so it does not count as a control plane error).

With `?stream=1` it sends server-sent events while the answer is written:

| Event | Data |
| --- | --- |
| `tool` | `{"name", "change"}`: it looks something up, or prepares a change (`name` is null when there is no such tool). Text before this was not the answer yet |
| `text` | `{"text"}`: the next piece of the answer |
| `done` | The same body as without `stream`. The last event |
| `error` | `{"code", "message", "status"}`: it failed after the first event. The last event |

What fails before the first event is an ordinary error response. Lines that start with `:` only keep the connection open. A reverse proxy must not buffer these responses: for nginx the API says so itself (`X-Accel-Buffering: no`), and Traefik does not buffer. When the client goes away, the answer is still finished and kept.
