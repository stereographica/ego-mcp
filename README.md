# ego-mcp

[![CI](https://github.com/stereographica/ego-mcp/actions/workflows/ego-mcp-ci.yml/badge.svg)](https://github.com/stereographica/ego-mcp/actions/workflows/ego-mcp-ci.yml)

**An MCP server that gives an LLM agent a continuous inner life: memories that fade and resurface, desires that build up, and questions it hasn't finished thinking about.**

A prompt can tell an agent who it is. It can't make today's session feel like the continuation of yesterday's. Saved logs don't solve that either, because reading a record of what you did isn't the same as picking up a thought you were in the middle of.

ego-mcp works on that gap. This is what an agent sees when it wakes up five days after its last session:

```text
Embers:
  ...excited about: Mika is performing the song live for the first time.
  ...moved about: Mika played me the bridge of the new song, nervous about the…

Last introspection (2026-09-04T20:00):
"Still open: is it fear of finishing, or of being heard?"

Open edges:
  [q_1de93f7f39] Do I like this song, or do I like being asked about it? (importance: 4)

Approaching: "Mika is performing the song live for the first time." (in about 3 days).

Desire currents: Something caught your attention and it won't let go.
Something needs to come out — more urgently than before.

---
What stayed with me? What's already pulling at me before I've even started?
If something echoes from before, maybe it's worth sitting with for a moment.
```

<sub>Real <code>wake_up</code> output from a short scripted history, trimmed for length.</sub>

## How it works

**Tools return something to think with.** Most responses have two parts: a little of the agent's current state, then a few open questions. There are no JSON dumps, and nothing tells the agent what to do. What it makes of the material is up to the model.

**Memory behaves like memory.** Every memory carries an emotion, an intensity, and links to other memories. Memories lose salience over time, but recalling them keeps them closer, and an old one can come back uninvited. Recurring themes condense into *notions*, which strengthen, weaken, and merge as experience accumulates.

**Desires are pressure, not commands.** Curiosity, social thirst, the need to express something: these build up over time and shift with recent emotions. The agent feels the pull and decides what to do about it. Doing nothing is a valid choice.

**Unfinished things stay unfinished.** Open questions persist across sessions, fade when neglected, and return when something related happens. The agent can also look forward to an event, and notice when it hasn't talked with someone for a while.

**Personality stays yours.** ego-mcp doesn't define who the agent is. That belongs in your `SOUL.md`, `CLAUDE.md`, or system prompt. ego-mcp handles how that someone carries on through time.

It makes no claim that a model actually feels anything. It provides structure that lets an agent act with continuity.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and an API key for embeddings, from either [Gemini](https://aistudio.google.com/apikey) or [OpenAI](https://platform.openai.com/api-keys). uv installs Python 3.14 if you don't have it.

**1. Get the code**

```bash
git clone https://github.com/stereographica/ego-mcp.git
cd ego-mcp/ego-mcp   # the server lives in a subdirectory
uv sync
```

**2. Connect your MCP client**

For Claude Code, run this from the same directory:

```bash
claude mcp add ego -e GEMINI_API_KEY=your-key -- uv run --directory "$PWD" python -m ego_mcp
```

For other clients that support stdio servers:

```json
{
  "mcpServers": {
    "ego": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/ego-mcp/ego-mcp", "python", "-m", "ego_mcp"],
      "env": { "GEMINI_API_KEY": "your-key" }
    }
  }
}
```

To use OpenAI, set `EGO_MCP_EMBEDDING_PROVIDER=openai` and `OPENAI_API_KEY` instead. For OpenClaw, see the [connection guide](ego-mcp/README.md#connecting-to-openclaw-via-mcporter).

**3. Tell the agent when to use it**

Add this to your `CLAUDE.md`, `AGENTS.md`, or system prompt:

```markdown
## ego-mcp usage
- Session start: `wake_up` → `introspect` → save reflection with `remember`
- Heartbeat (periodic check-in): `attune` → if needed `introspect` → act, or do nothing
- Before responding (important conversations): `consider_them` → `pause`
- After significant experiences: `remember` to save
```

That's all the prompting it needs, because the tool responses supply the rest when it's relevant. The first `wake_up` will be nearly empty. Continuity comes from use.

## Tools

The agent mainly works with seven tools:

| Tool | When the agent uses it |
|---|---|
| `wake_up` | To pick up where it left off |
| `attune` | To notice what it's feeling and what's pulling at it |
| `introspect` | To reflect on recent experience and open questions |
| `consider_them` | To think about the person it's talking with |
| `remember` | To keep an experience, along with how it felt |
| `recall` | To bring back related memories |
| `pause` | To check whether it means what it's about to say |

Nine more handle upkeep, such as consolidating memories, resolving questions, and tuning desires. The [tool reference](ego-mcp/docs/tool-reference.md) covers all sixteen.

## Your data

- **Storage is local.** Everything is kept in `~/.ego-mcp/data`. Set `EGO_MCP_DATA_DIR` to change that.
- **Text goes to your embedding provider.** Gemini or OpenAI receives the content of memories and search queries, including memories marked `private`.
- **Logs contain memory content.** The server writes tool inputs and outputs as plain text to `logs/` in the repository (`~/.ego-mcp/logs` when installed outside a checkout). Set `EGO_MCP_LOG_DIR` to change the location. Marking a memory `private` redacts it from `remember` and `recall` log entries, but other tools may still quote it.
- **ChromaDB, the vector store, sends its own usage telemetry.** Set `ANONYMIZED_TELEMETRY=False` to turn it off.

## Dashboard

An optional web dashboard shows how the agent's emotions, desires, relationships, and network of memories change over time. It reads the server's logs and data, and runs with Docker Compose. See the [dashboard guide](dashboard/README.md) to set it up.

## Documentation

- [Server guide](ego-mcp/README.md): configuration, desire settings, the optional nightly batch, and troubleshooting
- [Tool reference](ego-mcp/docs/tool-reference.md): parameters and example responses
- [Workspace guide](ego-mcp/docs/workspace-guide.md): what belongs in `SOUL.md`, `AGENTS.md`, and `HEARTBEAT.md`
- [Design philosophy](design/idea.md) and [tool design](design/tool-design.md) (Japanese): why it works this way
- [Changelog](CHANGELOG.md) (Japanese)

## Contributing

Bug reports and ideas are welcome in [issues](https://github.com/stereographica/ego-mcp/issues). Pull requests that change behavior need tests. [AGENTS.md](AGENTS.md) has the development setup and the checks CI runs.

## Acknowledgments

ego-mcp was inspired by [embodied-claude](https://github.com/kmizu/embodied-claude) by [@kmizu](https://github.com/kmizu).

## License

MIT
