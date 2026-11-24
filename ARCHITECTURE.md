# AVTARA Architecture and Response Flows

This guide describes the current implementation in the AVTARA repository, including the optional Google ADK chat path.

## 1. System architecture

```mermaid
flowchart TD
    Browser["Browser UI<br/>static HTML + avtara-shell.js"]
    API["FastAPI app<br/>backend/app/main.py"]
    Voice["Live voice router<br/>backend/app/voice_gemini.py"]
    Auth["Org resolution<br/>X-Org-Id / default<br/>optional Supabase JWT verification"]
    LLM["Text AI router<br/>OpenAI / Anthropic / Gemini"]
    Live["Gemini Live API<br/>platform voice key"]
    Services["Meeting, calendar,<br/>attendee and memory services"]
    Store["Data store<br/>Supabase REST or SQLite"]
    GCal["Google Calendar / iCal"]
    Attendee["Self-hosted Attendee<br/>Meet / Zoom / Teams"]
    Hooks["Organization webhooks"]
    Poller["Background calendar poller<br/>every 30 seconds"]
    ADKRunner["Optional ADK chat runner<br/>backend/app/adk_runner.py"]
    ADKAgent["Google ADK Agent<br/>adk_agent instructions + tools"]
    ADKTools["Org-bound ADK tools"]
    ADKLive["adk_live_agent wrapper<br/>not wired to FastAPI streaming"]

    Browser -->|"HTTP /api/*"| API
    Browser <-->|"WebSocket /ws/live<br/>PCM, text, video"| Voice
    API --> Auth
    API --> LLM
    API --> Services
    API -->|"use_adk or AVTARA_USE_ADK_CHAT"| ADKRunner
    ADKRunner --> ADKAgent
    ADKAgent --> ADKTools
    ADKTools --> Services
    Voice --> Live
    Voice --> Services
    Services --> Store
    API --> Store
    Services <-->|"calendar sync and events"| GCal
    Services -->|"dispatch bot"| Attendee
    Attendee <-->|"audio and video WebSockets"| Voice
    Attendee -->|"transcript / participant webhooks"| Voice
    Poller --> GCal
    Poller --> Attendee
    Services --> Hooks
```

### Runtime and main components

- **Web app:** `backend/app/main.py` defines the FastAPI routes, mounts `backend/static/`, adds the live-voice router, and registers the Meeting AI and planned enterprise modules. The container starts this app with Uvicorn.
- **Browser UI:** `backend/static/meetings.html` sends chat to `/api/chat` and opens `/ws/live` for browser microphone, speaker, camera, and screen-share interactions. Other pages manage tasks, settings, connectors, and billing.
- **Organization scope:** `backend/app/auth.py` resolves the organization from `X-Org-Id` or the demo default. When Supabase auth is configured and a bearer token is supplied, it verifies the token's user identity.
- **Text AI:** `backend/app/llm_router.py` chooses the organization's OpenAI, Anthropic, or Gemini configuration. Gemini can use the platform key when no company Gemini key is set.
- **Live voice:** `backend/app/voice_gemini.py` uses the platform Gemini Live key; it is separate from the company's text-model setting.
- **Meeting and calendar services:** `meeting_service.py`, `attendee_service.py`, and `calendar_service.py` handle summaries and tasks, bot dispatch, calendar events, and scheduled auto-join.
- **Storage:** `backend/app/store.py` selects Supabase REST when both Supabase URL and service-role key are configured; otherwise it uses environment-specific SQLite files. Calendar configuration, OAuth tokens, scheduled meetings, and connectors currently use SQLite directly, so those records remain local even when other store functions use Supabase. The Supabase migration enables RLS on selected organization, AI-config, meeting, task, usage, and known-face tables. Live frames, participant lists, active sessions/bot state, dispatch summaries, and ADK runner/session state are held in process memory and are not durable across restarts.
- **Modules:** `backend/app/modules/meeting_ai.py` registers the active Meeting AI module. `enterprise_stubs.py` registers Salesforce AI and SAP AI as planned modules, not implemented integrations.
- **ADK chat:** `backend/app/adk_runner.py` is an optional `/api/chat` path. It builds an ADK `Agent` and `InMemoryRunner` using the instructions and tool functions from `adk_agent/agent.py`. It wraps each tool with the request's `org_id`, removing that parameter from the model-visible schema. Unlike the default chat path, which uses the BYO-AI router, the ADK path uses a Google ADK model.
- **ADK live wrapper:** `adk_live_agent/agent.py` defines a separate `root_agent`, but it is not connected to the FastAPI live-audio WebSocket. Live browser audio still runs through `backend/app/voice_gemini.py`.
- **ADK runtime status:** `google-adk` is listed in `backend/requirements.txt`, and the Docker image installs it. The runner now imports `get_settings` and `get_ai_config`, both defined by the backend. The test suite verifies organization-bound tools and the API's routing branch, but mocks `run_adk_chat`; a real ADK model/tool turn is not covered by that test.

At startup, `main.py` initializes the store and starts the calendar poller. The poller periodically syncs configured iCal feeds and checks for meetings to auto-join.

## 2. Chat request and response flow

```mermaid
sequenceDiagram
    actor User
    participant UI as meetings.html
    participant API as POST /api/chat
    participant Org as resolve_org_id
    participant Route as Intent routing
    participant TextAI as BYO text AI
    participant Service as Meeting / calendar service
    participant Data as Store

    User->>UI: Enter a message
    UI->>API: JSON {message, voice} + org headers
    API->>Org: Resolve organization
    API->>API: Validate non-empty message
    alt ADK requested by use_adk or AVTARA_USE_ADK_CHAT=true
        API->>API: Import and call ADK runner with resolved org_id
        API->>Route: Invoke Agent with message and org-scoped session
        Route->>Service: Call organization-bound meeting/calendar tools
        Service->>Data: Read or persist organization data
        Service-->>Route: Tool result
        Route-->>API: reply and tools_used
        API->>Data: Save user and Alex messages
    else Default chat flow
        alt Message contains Meet / Zoom / Teams URL
            API->>Service: Dispatch attendee bot
            Service-->>API: Bot state or error
        else No meeting URL
            API->>Route: Match clear commands, else classify intent
            Route->>TextAI: Intent JSON with recent context
            TextAI-->>Route: action and extracted fields
            alt Action requires an operation
                Route->>Service: Join, leave, summarize, schedule, invite, etc.
                Service->>Data: Read or persist meeting/task data
                Service-->>API: Operation result
            else General question or past-meeting query
                Route->>Data: Load memory, meeting context, optional history
                Route->>TextAI: Generate answer
                TextAI-->>Route: Answer and model metadata
                Route->>Data: Save user and Alex messages
            end
        end
    end
    API-->>UI: JSON {ok, action, reply, ...}
    UI->>UI: Render reply and update bot status
```

### What the chat response contains

`/api/chat` returns JSON. The most common shape is `{ok, action, reply}`; successful actions can also include data such as `bot`, `result`, `tasks`, `meet_url`, or AI provider/model metadata. If required scheduling details are missing, Alex returns a follow-up question rather than creating an incomplete event. Most handled operation/AI failures return `ok: false` with an explanatory reply.

The route has several paths:

1. If `use_adk: true` is sent in the request, or `AVTARA_USE_ADK_CHAT=true` is set in the server environment, the route chooses ADK before checking for meeting URLs. The ADK path returns `action: "adk_chat"`, `reply`, and `tools_used`; it also saves the user/Alex exchange on success.
2. Otherwise, a meeting URL in the message is detected before intent classification and immediately dispatched to Attendee.
3. In the default path, clear leave, summarize, and link requests use deterministic shortcuts. Other messages are classified by the configured text model, with recent meeting/chat context included.
4. Default-path actions call their meeting or calendar service and return the service outcome. Scheduling and guest invitations can also involve Google Calendar and SMTP when configured.
5. General questions receive compact organization memory, recent meeting context, scheduled meetings, and matching past records when relevant. If a recent screen/webcam frame is available, the route may send it with the prompt to Gemini's image-capable completion; this visual path uses Gemini even if the configured text provider is OpenAI or Anthropic. The answer is returned and saved as a chat exchange.

Not every direct informational response is persisted: generic AI chat and several mutating actions save messages, while some direct join/link/details responses return without adding a chat-history row.

### Browser response handling

`meetings.html` displays the returned `reply`, updates the sidebar status after join/leave actions, and shows an explicit fallback message if no reply is returned. When the live `/ws/live` connection is already open and the HTTP action is `chat`, the UI also sends the text to that live session for a spoken response.

The browser UI sends `message` and `voice`, but does not send `use_adk`. To route browser chat through ADK, the server environment flag must be enabled. Direct API clients can instead set `use_adk: true`.

### Optional ADK chat execution

The ADK runner creates one in-memory runner per organization and uses a default session ID of `chat_<org_id>`. Its session history is process-local and is lost when the process restarts. The agent's tools are bound to the `org_id` already resolved by FastAPI, so the model does not choose the tenant.

The runner reads the organization's AI configuration and binds tool calls to the organization resolved by FastAPI. It is selected before the default chat's meeting-link shortcut when enabled. The current tests verify tool binding and select the route with a mocked runner; they do not prove that a live ADK model request succeeds.

## 3. Live browser voice response flow

```mermaid
sequenceDiagram
    participant UI as Browser microphone / camera / screen
    participant WS as WebSocket /ws/live
    participant Gemini as Gemini Live
    participant Tool as Calendar tool handler
    participant Data as Store

    UI->>WS: PCM audio, typed text, or JPEG frame
    WS->>Gemini: Realtime audio / text / video
    Gemini-->>WS: Input transcription
    WS-->>UI: JSON {type: "you", text}
    opt Gemini requests a declared calendar tool
        Gemini->>Tool: Function call
        Tool->>Data: Schedule, invite, search, or list
        Tool-->>Gemini: Function result
    end
    Gemini-->>WS: Output audio chunks and text transcription
    WS-->>UI: Binary PCM audio + JSON {type: "alex", text}
    Gemini-->>WS: Turn complete
    WS->>Data: Save Alex's completed utterance
    WS-->>UI: JSON {type: "turn_complete"}
    UI->>UI: Play audio and finalize transcript bubbles
```

The live route checks that the platform voice key is configured and enforces the organization's voice quota before connecting. It loads compact meeting context and organization memory into the model instructions. Voice seconds are recorded when the WebSocket session ends. Camera and screen frames are sent to Gemini as video input; the browser renders model audio and transcription as they arrive. This route is separate from the optional ADK chat runner and the standalone `adk_live_agent` definition.

## 4. Attendee meeting-bot flow

```mermaid
sequenceDiagram
    actor User
    participant API as FastAPI
    participant Bot as Attendee service
    participant Attendee as Self-hosted Attendee
    participant Audio as /ws/attendee
    participant Video as /ws/attendee-video
    participant Live as Gemini Live
    participant Hook as /api/attendee/webhook
    participant Data as Store

    User->>API: Join request or meeting URL in chat
    API->>Bot: join_meeting(org, URL, voice, video settings)
    Bot->>Attendee: Create bot with audio/video WebSocket URLs and webhook URL
    Attendee-->>Audio: Mixed PCM audio chunks
    Audio->>Live: Stream meeting audio
    Live-->>Audio: Generated audio chunks
    Audio-->>Attendee: Bot voice output
    Attendee-->>Video: Participant webcam / screenshare frames
    Video->>Live: Forward frames (rate-limited)
    Attendee->>Hook: Transcript and participant events
    Hook->>Data: Save transcript; learn participant names/faces
    Hook->>Live: Forward addressed transcript when a live session exists
    Attendee->>Hook: Bot ended / error event
    Hook->>Data: Summarize transcript, create tasks, route action items
```

The Attendee callback ignores Alex's own transcript to avoid self-echo. The webhook handler summarizes on a `bot.state_change` event, but the current join payload subscribes only to `transcript.update` and `participant_events.join_leave`; therefore that state-change summary path depends on Attendee delivering the event despite it not being requested. The chat `leave_meeting` action explicitly requests a summary after asking the bot to leave.

## 5. Post-meeting and task flows

- **Run a task:** `POST /api/tasks/run` sends the prompt to the organization's text AI, stores the result as a completed task, and returns the task plus provider/model metadata.
- **Summarize a meeting:** the meeting service reads up to 50 recent messages and requests JSON containing a short summary and action items. If AI generation/parsing fails, it returns a transcript-count summary and a generic follow-up task. Extracted tasks are stored as pending.
- **Route action items:** task text is categorized by keywords into Salesforce, SAP, or Meeting AI buckets. The latest dispatch is held in process memory, and configured connector URLs receive a `meeting.completed` webhook.
- **Calendar auto-join:** the poller syncs configured iCal feeds and dispatches Attendee for meetings inside the configured lead-time window. Meetings are marked joined after a successful dispatch.

## 6. Main API and data areas

| Area | Routes / entrypoints | Main implementation |
|---|---|---|
| Pages and health | `/`, `/meetings`, `/agents`, `/tasks`, `/settings`, `/connectors`, `/billing`, `/login`, `/health` | `backend/app/main.py`, `backend/static/` |
| Organization and AI settings | `/api/orgs`, `/api/org/ai-config`, `/api/org/plan`, `/api/org/usage` | `main.py`, `auth.py`, `store.py`, `crypto.py` |
| Chat and task execution | `/api/chat` (custom or optional ADK), `/api/tasks`, `/api/tasks/run` | `main.py`, `llm_router.py`, `adk_runner.py`, `meeting_service.py` |
| Meetings, participants, frames, and history | `/api/meetings/*`, `/api/attendee/webhook` | `main.py`, `voice_gemini.py`, `attendee_service.py` |
| Live voice and video | `/ws/live`, `/ws/attendee`, `/ws/attendee-video` | `voice_gemini.py` |
| Calendar and connectors | `/api/org/calendar/*`, `/api/org/connectors` | `main.py`, `calendar_service.py`, `store.py` |

## 7. Deployment and configuration

- Docker Compose runs one `avtara-api` service on port 8000. `backend/requirements.txt` supplies FastAPI, Google ADK, AI-provider, crypto, and HTTP dependencies.
- `APP_ENV` selects staging, production, or development settings. `backend/app/config.py` loads the matching `.env.<environment>` file when present.
- Supabase is optional; without its URL and service key, the store uses `backend/data/avtara_<environment>.db`.
- The platform Google key is required for Gemini Live voice. Each organization can configure a text provider separately; API keys are encrypted with Fernet before storage.
- Attendee, Google Calendar OAuth, SMTP, and outbound connectors are optional integrations and require their corresponding environment/configuration values.

## 8. Tests

`backend/tests/test_avtara.py` covers health/UI routes, organization isolation, encrypted AI settings, provider routing, attendee dispatch and webhooks, voice limits, calendar auto-join, context compaction, live tool calls, chat scheduling, past-meeting search, module registration, and ADK org-bound tools/route selection. Its ADK route test mocks the runner and does not verify actual ADK execution. This document was derived from source inspection; it does not claim that the test suite was run.
