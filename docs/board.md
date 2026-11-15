# Agent board trial

This local work board turns one authenticated ask into a checked brief, a repaired
Python source file, and a short summary. It needs Python 3.11+ and uses only the
standard library. The real trial also requires installed, authenticated Claude,
Codex pool, and Cursor CLIs. Run it from the repository root:

```sh
python3.11 -m unittest discover -s tests/trial -v
python3.11 tests/trial/run_e2e.py
```

The trial creates a missing-profile crash in a temporary repository and proves
that its test fails. Claude's subscription is exhausted until November 17, 2026,
at 08:00 Pacific. The trial keeps its real 429 response as evidence, then uses
Codex to write the brief and Cursor to check it independently. A recorded usage
limit replaces the first Codex build call. The runner pushes `HANDOFF.md` to a
local bare remote before Cursor repairs the source. Both scratch tests must pass
before the verifier records completion. This acceptance run targets the current
Claude outage. After its reset, the backend-specific assertions need a new
scenario. The trial prints the digest and model call count, appends the run log,
and removes its scratch repositories and board. The log stays at
`/var/folders/j4/z21hf01d3r7441mpq3f0hsz00000gn/T/opencode/agent-kit-design/poc/trial/e2e-log.txt`.

Briefs try Claude, Codex, then Cursor. The checker uses that order and excludes
the brief's writer. Builds try Codex, Cursor, then Claude. After a usage limit,
the runner skips that backend for the rest of the run. It records Claude's known
reset time, so no run retries Claude after its first limit response.

Cursor uses the installed subscription with `AGENT_CLI_CREDENTIAL_STORE=file`.
It runs in the target repository without a model flag or API key. Briefs and
checks use read-only ask mode. Only builds receive `--force`. Build responses
contain JSON source patches, which the runner restricts to existing product
Python files. The runner owns commits and pushes. A backend switch always pushes a handoff first.

For another local trial, create a clean target repository with a `main` branch,
a local bare `origin`, and `board-verify.json` committed on `main`:

```json
{"commands": [["python3.11", "-m", "unittest", "discover", "-v"]]}
```

```sh
bin/agent-board --board /tmp/my-board ask --author duy 'Fix the reported crash'
bin/agent-board --board /tmp/my-board run --once --repo /tmp/my-target
bin/agent-board --board /tmp/my-board digest
```

The local CLI is the trusted front door. Its `--author` flag is not remote
authentication. The board enforces writer identities and rejects forged quoted
approvals. Its 15-minute leases carry a generation number, so an expired runner
cannot write after another runner claims the item.

The digest comes from board state and emits nothing when its output is unchanged.
A caller may invoke it on new asks and at 08:00 and 17:00. This trial installs no
scheduler or messenger. It shows at most three asks and discloses pending overflow.
Work becomes unknown after two hours without an update. One-way work stops at a
card and requires an authenticated Duy answer through the board API. The trial
CLI has no answer command.

There is no real Grok Bot, private agent-control repository, GitHub network
adapter, paid fallback, production merge, or release in this trial.
`GitHubIssuesBoard` exercises issue bodies, labels, and authored comment markers
against recorded fixtures only. Board files and local callers are trusted.
Production credentials and identity provisioning remain outside this trial.

The completed outage trial passed all acceptance assertions. The successful run
used four real calls: one rejected Claude request, a Codex brief, a Cursor check,
and a Cursor build. Across two attempts, it used seven real calls. The first
attempt exposed Cursor's prose-prefixed JSON response, which the parser now
accepts. All 39 unit tests pass, and the successful run removed its scratch data.
