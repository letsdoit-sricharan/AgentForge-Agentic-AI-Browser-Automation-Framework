# AgentForge

[![CI](https://github.com/letsdoit-sricharan/AgentForge-Agentic-AI-Browser-Automation-Framework/actions/workflows/ci.yml/badge.svg)](https://github.com/letsdoit-sricharan/AgentForge-Agentic-AI-Browser-Automation-Framework/actions/workflows/ci.yml)

AgentForge is a production-grade Agentic AI Automation Framework capable of understanding natural language, planning complex workflows, and autonomously interacting with websites through browser automation.

## Project Structure

The repository is structured as a multi-container application:

```
AI_project/
├── .github/              # CI/CD Workflows
├── backend/              # FastAPI Application (Python)
│   ├── app/              # Core API Logic, Database, Models & Schemas
│   └── tests/            # Backend unit & integration tests
├── frontend/             # React + Vite chat app (TypeScript), see frontend/README.md
├── runtime/              # Agent Orchestration (Intent, Planning, Execution, State, etc.)
├── browser_engine/       # Isolated Playwright-based Browser Automation Layer
├── plugins/              # Independent Website Integrations
│   ├── sdk/              # Common SDK Interfaces for all plugins
│   └── bookmyshow/       # BookMyShow custom validation & workflow implementation
├── shared/               # Shared constants, config, exceptions, and logging
├── docker/               # Additional Docker utilities and configurations
├── docs/                 # System design and architecture documentation
└── scripts/              # Helper script utilities
```

## Getting Started

### Prerequisites

- [Docker](https://www.docker.com/) & [Docker Compose](https://docs.docker.com/compose/)
- [Python 3.11+](https://www.python.org/) (for local backend development)
- [Node.js 18+](https://nodejs.org/) (for local frontend development)

### Quick Start with Docker Compose

1. Clone the repository and navigate to the directory:
   ```bash
   cd AI_project
   ```

2. Copy the settings and set a database password (letters and digits):
   ```bash
   cp .env.example .env
   ```
   Set `POSTGRES_PASSWORD` in `.env`; optionally add your LLM provider keys
   (`LLM_API_KEY` and `LLM_MODEL`, optionally a fallback provider).

3. Start all services:
   ```bash
   docker compose up -d --build --wait
   ```
   The app is at `http://localhost:8080`. Only that port is published; the
   API, the job worker and Postgres are reachable only inside the stack.

4. Create a user. Every API request needs one, and the app asks for the token:
   ```bash
   docker compose exec api python -m app.cli users add <name>
   ```
   The token is printed once; only its hash is stored. Without Docker, run
   `python -m app.cli users add <name>` in `backend/`. See
   [docs/SECURITY.md](docs/SECURITY.md) for tokens, limits and what is never stored.

Saved preferences (M18): under **Preferences** in the app, or in the chat ("remember my city is
Chennai", "from now on I like the back rows", "forget my budget"). A request uses them only for
what it leaves out; a saved theatre or language only puts those shows first.

Watching (M19): "tell me when tickets open for Dune in Mumbai on 5 Jan". The agent checks every
30 minutes (a quick read-only look, no seat maps) until the date is open, then looks up the shows
and leaves them in the task for you to choose; it never chooses or books by itself. You are told by
the bell at the top of the app, and by a browser notification while a tab is open if you allow it.
Nothing is sent outside the app. **Stop watching** ends it; it also ends after the show date.

Deploying to a server (HTTPS, releases from tags, the smoke test, backups):
[docs/DEPLOY.md](docs/DEPLOY.md).

## Documentation

For architectural and system design details, refer to:
- [PLATFORM_ARCHITECTURE.md](file:///e:/projrcts/AI_project/PLATFORM_ARCHITECTURE.md)
- [SYSTEM_DESIGN.md](file:///e:/projrcts/AI_project/SYSTEM_DESIGN.md)
- [AGENT_RUNTIME.md](file:///e:/projrcts/AI_project/AGENT_RUNTIME.md)
- [BROWSER_ENGINE.md](file:///e:/projrcts/AI_project/BROWSER_ENGINE.md)
- [PLUGIN_SDK.md](file:///e:/projrcts/AI_project/PLUGIN_SDK.md)
- [PROJECT_GUIDE.md](file:///e:/projrcts/AI_project/PROJECT_GUIDE.md)

## License

This project is licensed under the MIT License - see the [LICENSE](file:///e:/projrcts/AI_project/LICENSE) file for details.
