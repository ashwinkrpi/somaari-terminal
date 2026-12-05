# Decisions

Running log of non-obvious design choices. Format: date — decision — reason.

## Dependencies

- 2026-09-27 — Depend on `PySide6-Essentials>=6.8,<6.9`, not the `PySide6` meta-package. — Essentials
  has QtCore/QtGui/QtWidgets, which is all we use; it skips ~129 MB of Addons (venv 327 MB vs ~589 MB).
  Capped below 6.9 because this Pi runs Debian 12 (glibc 2.36): pip tops out at 6.8.0.2 for aarch64
  (`manylinux_2_31` wheels); later wheels need a newer glibc. Revisit if the OS moves to Debian 13.
- 2026-09-27 — pydantic v2 — typed, `extra="forbid"` validation at config and (later) AI boundaries.
- 2026-09-27 — PyYAML (`safe_load` only) — human-editable config files.
- 2026-09-27 — python-dotenv — load API keys from `.env` (used from Stage 6); tiny, no deps.
- 2026-09-27 — platformdirs — XDG config/data paths without hard-coding the home directory.
- 2026-09-27 — Dev: pytest, pytest-qt (`qt_api = pyside6`), ruff (lint + format; `S` bandit rules on).
- 2026-09-27 — Build backend: setuptools with a `src/` layout — standard, no extra tool to install.
- 2026-09-27 — Bash parser for security.py: `tree-sitter` 0.26 + `tree-sitter-bash` 0.25 (MIT,
  aarch64/cp311 manylinux wheels, ~3.7 MB installed, ~80 ms cold import, ~1 ms per validate warm),
  not `bashlex` (0.18). — Both were evaluated on the Pi against the tricky inputs. bashlex is GPLv3+,
  last released 2023, and fails to parse `time …`, `[[ … ]]`, `case`, `$(( ))` and `coproc`, so those
  would always need confirmation when typed and be blocked from AI. tree-sitter parses the full
  grammar; the cost is our own quote-removal code (`_Analysis.value`), which treats any node type it
  doesn't know as "computed at run time" (fails safe). Imported lazily; `security.warm()` runs on
  the worker pool at window start.
- 2026-09-28 — *(Superseded 2026-10-23, see below.)* `anthropic>=1.8,<2` (official SDK) for the Claude fallback. 1.x is built on httpx2 (already
  installed); new transitive deps: jiter (Rust, aarch64 wheel, 0.8 MB), docstring-parser, sniffio.
  Installed size 18 MB; `import anthropic` takes ~1.0 s on the Pi, so it is imported only inside
  `AnthropicClient._sdk()` — i.e. only when a request actually falls back to Claude.
- 2026-09-28 — OpenRouter and Ollama use **httpx2** directly (declared `httpx2>=2.13,<3`), not `httpx`
  as the Stage 8 prompt said. — httpx2 (Pydantic's maintained httpx fork, same API) is already
  pulled in by typesafe-sdk and anthropic 1.x; adding httpx would mean a second HTTP stack. No
  openai SDK: the OpenAI-compatible endpoint needs one POST and a small SSE parser.
- 2026-10-23 — The Claude fallback calls the Messages API over httpx2 directly; the `anthropic`
  SDK is no longer a dependency. — The app makes one request type (POST /v1/messages, plain for
  proposals, streamed for answers), already done the same way for OpenRouter. Dropping the SDK
  removes 19 MB of packages (anthropic, jiter, docstring-parser, sniffio) and the ~1 s import
  (~26 MB RSS) on the first fallback. `anthropic-version` stays `2023-06-01`, the version SDK
  1.x sent, so the request and response shapes are unchanged; moving to a newer API version is
  a separate change. Errors map as before: HTTP status → `status_error`; an `error` event inside
  a 200 stream maps its `error.type` to the documented status (`overloaded_error` → 529, …).
  No retries, as before (`max_retries=0`). `install.sh` uninstalls those four packages from
  existing venvs, each only if nothing installed still requires it. This drops the SDK's typed
  responses; `parse_message` and `parse_sse_line` validate the few fields we read and treat
  anything else as `invalid`, which moves the chain on.

## Config

- 2026-09-27 — `config/default.yaml` is read from the repo (path relative to the package), not bundled
  as package data. — The app ships as an editable install from the repo (venv + install.sh). If the
  file is missing, the Pydantic defaults are used; a test keeps the YAML and the model defaults equal.
- 2026-09-27 — Overlay merge: nested mappings merge, lists replace. — Lets a user change one key
  without copying a section, while list settings (e.g. browser fallbacks) stay predictable.
- 2026-09-27 — Config models are frozen and `get_config()` is cached (`get_config.cache_clear()` to
  reload). — One immutable snapshot per load; no module mutates shared settings.
- 2026-09-27 — `security.extra_blocked_patterns` can only add to the hard-block list. — Config must not
  be a way to weaken the policy.
- 2026-09-27 — Generator order: OpenRouter `openrouter/free` first, Claude API fallback
  (`generator.providers: [openrouter, anthropic]`). — Use the free tier first; Claude only when the free
  answer fails or is unusable. `openrouter/free` (Free Models Router) confirmed on openrouter.ai: it
  picks a free model per request (quality/JSON discipline vary, rate-limited, some free providers
  may log prompts), so Stage 8 must validate output strictly and fall back on bad answers, not only
  on network errors. `privacy.allow_cloud: false` still disables both.
- 2026-09-27 — The Anthropic model id stays `null` until verified in Stage 8. — Don't guess ids.
- 2026-09-28 — (Stage 8) Anthropic model = `claude-haiku-4-5` (Claude API models overview; snapshot
  `claude-haiku-4-5-20251001`). `generator.timeout_s` → per-provider `generator.timeouts`
  (openrouter 45 s — some free models reason first; anthropic 20 s); new `answer_max_tokens`
  (1024), `openrouter_reasoning_tokens` (1024), `max_request_chars` (4000),
  `privacy.output_chars` (2000). No user config existed, so nothing breaks.
- 2026-09-27 — No Jev thresholds in config. — CLAUDE.md: they live only in `ai/jev_questions.py`.
- 2026-09-28 — (Amends the line above.) The threshold *numbers* still live only in
  `ai/jev_questions.py`; config gains `router.act_threshold` / `router.ask_threshold`, default `null`
  = "use jev_questions.py", validated 0–1 with ask ≤ act. — The Stage 6 spec names these keys and
  the Stage 10 settings dialog edits thresholds; an override keeps one source for defaults.
- 2026-09-28 — New config: `jev.model` (`jev-latest`), `jev.max_retries` (1), `jev.log_decisions`,
  `privacy.share_paths` (false). `router.timeout_s` is the total Jev budget (retries included),
  `jev.timeout_s` the per-attempt HTTP timeout.

## Jev routing (Stage 6)

TypeSafe API contract as used here — summarised from the pages read on 2026-09-28 (SDK 0.7.2):
[System One](https://docs.typesafe.ai/concepts/system-one),
[State](https://docs.typesafe.ai/concepts/state), [Primitives](https://docs.typesafe.ai/primitives),
[Choice](https://docs.typesafe.ai/primitives/choice), [Noul](https://docs.typesafe.ai/primitives/noul),
[Confidence](https://docs.typesafe.ai/confidence),
[Intent routing](https://docs.typesafe.ai/patterns/intent-routing),
[Confidence-gated routing](https://docs.typesafe.ai/patterns/confidence-routing),
[Speculative fan-out](https://docs.typesafe.ai/patterns/fan-out), [Models](https://docs.typesafe.ai/models),
[Jev 1.13 jaggedness](https://docs.typesafe.ai/model-jaggedness/jev-1.13),
[Python SDK](https://docs.typesafe.ai/sdk/python), [usage](https://docs.typesafe.ai/sdk/python/usage),
[sync client](https://docs.typesafe.ai/sdk/python/api/clients/sync),
[responses](https://docs.typesafe.ai/sdk/python/api/types/responses),
[retries](https://docs.typesafe.ai/sdk/python/api/retries),
[exceptions](https://docs.typesafe.ai/sdk/python/api/exceptions),
[constants](https://docs.typesafe.ai/sdk/python/api/constants).

- Request: `TypeSafeClient(api_key, model, retry, timeout, headers, transport | http_client,
  base_url)`; `client.system_one(state, questions, model=, retry=, timeout=, response_model=)`.
  Defaults: model `jev-latest`, 10 s per HTTP operation, key from `TYPESAFE_API_KEY`. A missing or
  malformed key raises `TypeSafeError` when the client is built, before any request.
- State: string, JSON object or array of text; the docs recommend an object with descriptive field
  names, referenced from instructions by backticked path. Question ids are **not** sent to the model.
- Choice: `criteria` maps option → description (string, object or null; up to 255 options); answer
  `choice`, `probabilities` (sum ≈ 1), `confidence` (0–1, computed from how peaked the distribution
  is). Noul: optional `criteria` `{true, false}`; answer `noul` = P(yes), no confidence.
- Several questions in one request see the same state, are answered independently and in parallel;
  the docs recommend asking all needed (including speculative) questions in one call.
- `RetryPolicy(max_retries=2, backoff_initial=0.5, backoff_max=5.0, backoff_jitter=0.25,
  http_statuses={408, 429, 5xx}, respect_retry_after=True, api_connection_error=True,
  api_timeout_error=True, exceptions, predicate, timeout=30.0)` — `timeout` is the total budget per
  call including retries.
- Exceptions: `TypeSafeError` ⊃ `TypeSafeAPIError` (`status`, `body`, `headers`, `request_id`) ⊃
  BadRequest 400 / Authentication 401 / PermissionDenied 403 / NotFound 404 / UnprocessableEntity
  422 / RateLimit 429 (`retry_after_ms`) / InternalServer 5xx / ResponseValidation (`field_path`);
  `TypeSafeAPIConnectionError` ⊃ `TypeSafeAPITimeoutError`.
- Confidence docs: three ranges (act / proceed with caution / don't act), thresholds scale with
  risk, start conservative and tune on your own data; the pattern pages use a 0.5–0.6 floor.
- Jaggedness (jev-1.13): reads instructions literally, weak at counting/dates/numbers, accuracy
  drops with irrelevant state, doesn't generate text; include a no-match option.
- Models: `jev-latest` and `jev-preview` both → `jev-1.13.0`; pin the version once thresholds are
  tuned. Response `model` reports the versioned id (logged).

Decisions:
- 2026-09-28 — Official `typesafe-sdk>=0.7.2,<0.8` (pure Python, 36 KB) — required by CLAUDE.md.
  Pulls httpx2/httpcore2/anyio/h11/idna/truststore/tenacity, all pure-Python wheels ~100 KB each;
  pydantic ≥2.12 already met. Imported lazily (~240 ms) inside `jev_client`/`jev_questions` so window
  start-up is unchanged. The `typesafe_sdk` logger is capped at WARNING because at DEBUG it logs
  request bodies (the user's text) unredacted.
- 2026-09-28 — Sync `TypeSafeClient` called on the worker pool, not `AsyncTypeSafeClient`. — Our
  jobs are QRunnables with no event loop; one client is built lazily and reused (keep-alive), and
  `close()` runs at window close.
- 2026-09-28 — One request, two questions: intent Choice (8 options, each with `what` / `not_for` /
  `examples`) + destructive-risk Noul with true/false criteria. Instructions point at `request` in a
  small state: `request`, `system.{os,desktop}`, `current_folder` (folder name only unless
  `privacy.share_paths`), `installed_apps` (installed config aliases, ≤30). — Fan-out and State
  pages; jaggedness page on literal reading and irrelevant state.
- 2026-09-28 — The SDK validates the answers via `response_model` (SystemOneResponse + required
  `intent: ChoiceAnswer`, `destructive: NoulAnswer`), then our strict `JevDecision` (extra
  forbidden) rejects any choice or probability key outside our options. Anything else →
  `JevBadResponse` → "Router error: invalid decision received." — Typed output guarantees shape,
  not that the model stayed in our option set.
- 2026-09-28 — Error mapping: 401/403 or a malformed key → `JevAuthError`; 429 → `JevRateLimited`;
  5xx, connection errors and timeouts (after retries) → `JevOffline`; other 4xx and response
  validation → `JevBadResponse`; disabled / `allow_cloud` off / no key → `JevUnavailable` without a
  request. All but bad-response show "AI routing unavailable — type a command, path or URL." and
  status "Jev offline" ("Jev off" when disabled in config).
- 2026-09-28 — Gates: confidence ≥ act (0.75) → act; ≥ ask (0.5) → chooser; below → "I couldn't
  confidently work out what you want." + chooser. Starting values: the 0.5 floor follows the docs;
  0.75 sits above it because acting opens a browser. Calibrate from the decision log (Stage 13).
  First live smoke run: 16/16 Part E inputs answered as expected at confidence 1.00; ambiguous
  `python` came back `unknown` at 0.45 → unsure.
- 2026-09-28 — Stage 6 carries out only `web_search` (query = detector's prefix extractor, else the
  raw text) and `help`. shell_request / open_* get no `RouteDecision` (it would need a command or a
  target that doesn't exist yet), so a Jev answer can never fall back to running the raw text.
- 2026-09-28 — `DESTRUCTIVE_RISK_THRESHOLD = 0.5` is display-only now ("may change system state");
  Stage 8 turns it into `security.validate(…, ai_risk_hint=True)`, which can only raise a verdict.
- 2026-09-28 — Decision log: separate rotating `logs/jev-decisions.jsonl` on its own logger (outside
  the `somaari_terminal` tree). One line per request: ts, redacted input (≤500 chars), model, request_id,
  `questions_version` (hash of the question text, so data from different wordings stays apart),
  answer, probabilities, confidence, destructive_risk, gate, thresholds used, latency_ms,
  input_tokens — or `error` kind. Off with `jev.log_decisions: false` or `logging.enabled: false`.
- 2026-09-28 — Status bar: "Jev ready" (key present, never called — no start-up ping), "Jev ok",
  "Jev offline", "Jev error", "Jev off". Updated only after a call.
- 2026-09-28 — Stop while Jev is thinking abandons the lookup at once (the HTTP call can't be
  interrupted; its answer is dropped). `done` from an abandoned worker no longer resets the current
  job. — The prompt must not wait up to `router.timeout_s`.
- 2026-09-28 — `.env` loading (`envfile.py`): repo-root `.env`, then `~/.config/somaari-terminal/.env`;
  only the three known key names are copied into `os.environ`, never overriding what is already set.
  Called from `app.run()` and the smoke script, never from config or tests. — Other `.env` entries
  must not reach child processes.

## Target resolution (Stage 7)

Docs read (2026-09-28): [Line-by-line search](https://docs.typesafe.ai/cookbooks/semantic_find)
— tag items with ids in the state, ask a Choice over the ids with `None` descriptions (≤255
options), and in the same request a Noul on whether any item answers, because Choice
probabilities always sum to 1 and some item ranks first even when none fits;
[Skill suggestion](https://docs.typesafe.ai/cookbooks/skill_suggestion) — the Choice decides
*which*, an absolute Noul decides *whether*; a second request is warranted when the first answer
determines what evidence to fetch.

- 2026-09-28 — Two requests for `open …`: the intent request (Stage 6) decides which kind of
  candidates to gather, then a target request picks one. Only for a confident open_* intent
  (+~300 ms). — The candidate list depends on the intent, and sending file names with every
  request would be both noise (jaggedness: irrelevant state) and a privacy cost.
- 2026-09-28 — Candidates go in the state as `{"c01": label, …}`; the Choice options are the ids
  (descriptions `None`) plus `none`; `target_exists` Noul alongside. Ids are opaque and assigned
  per request. `JevClient.resolve_target` rejects any choice or probability key it didn't offer.
  The opened path always comes from our `Candidate`, never from Jev's text.
- 2026-09-28 — Open only when choice ≠ `none`, confidence ≥ act threshold and exists ≥
  `TARGET_EXISTS_THRESHOLD` (0.5, in `jev_questions.py`); else a chooser with the top ≤5 by
  probability. First live run: 7/7 on a fixture home; the no-match request ("banana recipe")
  scored exists 0.22 → chooser.
- 2026-09-28 — Gathering bounds: cwd depth `candidates.cwd_depth` (1, max 2); `recent_limit` (15)
  newest files per recent dir; `max_candidates` (100, ≤120 < 255); ⅔ of the cap for cwd so recent
  dirs aren't starved; `scan_time_s` (0.3) checked per entry — on expiry we use what was found.
  `os.scandir` + DirEntry stat; symlinks listed only if their target is inside home (or inside
  cwd when cwd is outside home), symlinked dirs never entered. Dot-entries only when the request
  says "hidden" or names a `.file`. Dedupe by path (a symlink and its target are separate
  entries). Measured on the Pi: 2–5 ms for files, ~50 ms for apps (first .desktop scan).
- 2026-09-28 — Type words (pdf, photo/screenshot, video, music, document, spreadsheet, text/
  markdown, python/script) filter open_file candidates by extension, falling back to unfiltered
  when nothing matches. Relative ages ("yesterday", "3 days ago", "last week", "in July") and
  sizes are computed in code — the jaggedness page: dates and numbers belong in code.
- 2026-09-28 — Privacy: labels carry name, type, size, age and a *relative* location ("in
  Downloads", "in current folder/docs", `bookmark "projects"`). `privacy.share_filenames: false`
  drops names (bookmark names stay — they are config words); `share_paths: true` switches to full
  paths. The decision log records only the chosen id and its kind, never labels or paths.
- 2026-09-28 — Chooser = underlined anchors in the output (`QTextCharFormat.setAnchorHref`,
  `anchorAt` on release; hand cursor via viewport mouse tracking, no timers). Hrefs are
  `choose:<serial>:<id>`; the window resolves them only against the current chooser's own
  id→Candidate map, which any new submission (or Ctrl+L) expires. A forged href, stale serial or
  path-looking id prints "that choice has expired" and opens nothing.
- 2026-09-28 — `candidates.bookmarks` default `{}` (name → `~/…` or absolute; names lowercased);
  bookmarks are listed before home's top-level folders so they keep their bookmark label.

## Generator (Stage 8)

Docs read 2026-09-28. OpenRouter ([llms.txt](https://openrouter.ai/docs/llms.txt)):
[Free Models Router](https://openrouter.ai/docs/guides/routing/routers/free-router.md) filters
free models by what the request needs (tools, images, structured outputs) then picks one at random;
the response `model` names it. [Structured outputs](https://openrouter.ai/docs/guides/features/structured-outputs.md):
`response_format {type: json_schema, json_schema {name, strict, schema}}`, support varies by
provider, `provider.require_parameters: true` routes only to endpoints that support every
parameter. [Limits](https://openrouter.ai/docs/api_reference/limits.md): free models 20 req/min,
50/day (1000/day after $10 of credits), 429 `{error: {code, message, metadata}}`.
[Errors](https://openrouter.ai/docs/api_reference/errors-and-debugging.md): 400/401/402/403/408/
429/502/503, and errors inside a 200 once a stream has started.
[Streaming](https://openrouter.ai/docs/api_reference/streaming.md): SSE, `:` comment keep-alives,
`data: [DONE]`, closing the connection cancels. [Reasoning tokens](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens.md)
count against `max_tokens`; a model that runs out returns `finish_reason: length` and no content.
Claude ([structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)):
`output_config.format` json_schema, Haiku 4.5 supported, `additionalProperties: false` required.
Python SDK 1.x: `Anthropic(api_key, timeout, max_retries, http_client)`, no `temperature` in 1.x
signatures; `APITimeoutError ⊂ APIConnectionError`, `APIStatusError` subclasses per status.
Ollama ([api.md](https://github.com/ollama/ollama/blob/main/docs/api.md)): `/api/version`,
`/api/chat` with `format` = JSON schema and `options.num_predict`, NDJSON stream.

- 2026-09-28 — Fallback on **any** provider error, not only the listed ones (timeout, 429, 5xx,
  invalid JSON). — Decided with the user: a bad OpenRouter key, 402 (no credits) or a 400 from one
  free model must not block Claude; nothing runs either way. Only a valid answer is final.
- 2026-09-28 — "cannot" = an empty command or an explanation starting with "cannot". It is a valid
  answer, so final (no fallback) and nothing runs.
- 2026-09-28 — Strict parsing: the whole reply must be one JSON object with exactly `command` and
  `explanation` (extra fields rejected, ≤1000/≤500 chars). One surrounding ``` / ```json fence is
  tolerated — several free models add it even in JSON mode; prose around the JSON is not.
- 2026-09-28 — One retry per provider, only after an invalid answer (or a length cut-off / Claude
  refusal). Network/429/5xx move on at once. SDK retries are off (`max_retries=0`). — The chain is
  the retry, and a waiting prompt beats a slow one.
- 2026-09-28 — Error text: any invalid answer in the chain → "Router error: invalid proposal
  received." (Part E); otherwise "AI generator unavailable — openrouter: rate limited · anthropic:
  key rejected or no credits". An Anthropic 400 that says "credit balance" counts as an account
  problem (auth), because the first live run hit exactly that.
- 2026-09-28 — OpenRouter requests send `provider.require_parameters: true` with the json_schema.
  The free router already filters on structured outputs; this also keeps its fallback providers to
  ones that honour the schema. Three live smoke runs: every answer OpenRouter returned was valid
  JSON on the first try (no retries needed); the failures were the free tier's 429s (20 req/min)
  and one 400 from a free model — both fell through to the next provider as intended.
- 2026-09-28 — OpenRouter max_tokens = `generator.max_tokens` + `openrouter_reasoning_tokens`. No
  `reasoning` parameter: with `require_parameters` it would restrict the router to reasoning models.
- 2026-09-28 — Context sent: `GenContext` (request capped + redacted, OS, shell name, cwd per
  `share_paths`). No candidate names: Stage 7 candidates are gathered only for open_*, and listing
  files for every shell request would be a privacy cost. The prompt tells the model the command
  runs in `current_folder` and to call it `.` — the first live run produced `find <username> …` from
  the folder *name* (it was confirm-gated).
- 2026-09-28 — "summarise that" is detected in code (`refers_to_last_output`: verb + that/this/it/
  the output/above, ≤12 words, no `: text` of its own). The window keeps the ANSI-stripped tail of
  the last command's output (`OutputTail`, ≤ `privacy.output_chars`, 0 disables), redacted again
  when sent. — Part of Stage 9's "summaries only" rule arrives early; the full output never leaves.
- 2026-09-28 — Jev stays gated by `privacy.allow_cloud` (unchanged). Consequence: with cloud off,
  AI routing is off, so even an enabled Ollama is only reachable once Jev can run. Revisit if a
  local-only mode is wanted.
- 2026-09-28 — Generation runs in its own worker after the Jev job (state "Thinking…"), so the
  `[AI] intent` line shows first. Stop abandons a proposal the way it abandons a Jev lookup (its
  answer is dropped); a streaming answer also sees the cancel event and closes the connection.
- 2026-09-28 — Allowed proposals run immediately (Part E "runs it without a dialog"). Editing is
  Alt+E (decided with the user; Ctrl+E is readline's end-of-line) or the "edit instead" link, and
  Cancel in the confirm dialog also puts the command in the input. Once sent from the input it is
  **user-typed** and gets the user-origin policy — the user has read and sent it.
- 2026-09-28 — ask_ai answers fall back only before their first chunk; a later error ends the
  answer with "answer cut short (<kind>)" instead of starting over with another model. Leading
  blank lines are dropped.
- 2026-09-28 — `generator.available()` runs inside the Jev worker job (it may probe local Ollama),
  never on the GUI thread; cloud availability is config + key only, no pings.

## Redaction and logging

- 2026-09-27 — `-p<pass>` is only masked in mysql/mariadb commands and `sshpass -p`. — Elsewhere `-p`
  means ports/parents (`ssh -p2222`, `mkdir -p`, `cp -pr`); masking those would make logs useless.
- 2026-09-27 — High-entropy rule: token ≥24 chars from `[A-Za-z0-9+_=-]`, ≥2 upper, ≥2 lower, digits in
  ≥2 separate runs, Shannon entropy ≥3.8; pure hex/UUIDs excluded. — Catches opaque keys without
  masking git hashes, checksums, wheel names or `CamelCaseNames2024`. Trade-off: all-lowercase or
  pure-hex secrets without a known prefix or a secret-named variable are not masked.
- 2026-09-27 — Colon form (`name: value`) skips the bare words `pass`/`pwd`. — Avoids masking output
  like `Tests pass: 12`. `KEY`-named fields (e.g. "sort key: name") may still be over-masked; accepted.
- 2026-09-27 — Logging goes to the `somaari_terminal` logger tree only (propagate off), JSONL with UTC ms
  timestamps; redaction runs on the final formatted message and tracebacks. — Third-party libraries
  can't bypass redaction by writing to our file, and `%`-args are redacted after interpolation.
- 2026-09-27 — `--check` is read-only (creates no dirs) and exits 2 on invalid config. — Safe to run
  anywhere; a non-zero code makes a broken user config visible to scripts.

## GUI

- 2026-09-27 — Background work uses a private `QThreadPool` (2 threads) + `QRunnable` `Worker` with a
  signals object; callers connect signals *before* `pool.start()`. Cancellation is cooperative
  (`threading.Event`, `ctx.sleep()` returns early). — No extra QThread subclass per job; connecting
  first avoids losing early output emitted before the connection exists.
- 2026-09-27 — `Worker` lives in `gui/`, not core. — Core (executor etc.) stays Qt-free; the GUI wraps
  core calls in workers. Job exceptions are logged and reported through `redact_text`.
- 2026-09-27 — Ctrl+C always means stop, even with a selection; copy is Ctrl+Shift+C (output
  selection first, else input selection). — Matches terminal convention; no ambiguous double role.
- 2026-09-27 — All keys are handled by the command input; the read-only output forwards any key it
  doesn't use (PageUp/Down, Ctrl+Home/End, Ctrl+Shift+C) to the input. — One place for key logic;
  typing after clicking in the output still lands in the input.
- 2026-09-27 — Ctrl+Shift+V pastes as a single line (newlines → spaces); Ctrl+D with text deletes the
  character under the cursor. — The input is single-line; a pasted newline must never act as Enter.
- 2026-09-27 — Font: configured family if installed (case-insensitive), else DejaVu Sans Mono →
  Liberation Mono → Noto Sans Mono → FreeMono, else Qt's system fixed font. — `QFontInfo.fixedPitch()`
  is unreliable here (fontconfig maps `Monospace` to Noto Sans Mono and reports it proportional).
- 2026-09-27 — Prompt uses `getpass.getuser()`, short `socket.gethostname()`, `Path.home()` for `~`;
  cwd is the launch directory until the session cwd arrives with builtins. — No hard-coded user/host.
- 2026-09-27 — `app.run()` sets SIGINT to default and refuses to start without DISPLAY/WAYLAND_DISPLAY/
  QT_QPA_PLATFORM. — Ctrl+C in the launching SSH shell quits (Qt never returns to Python for signals);
  a missing display gives a clear hint instead of a Qt abort.
- 2026-09-27 — Command history is in memory only for now. — Persistence belongs with history.py.

## Executor and builtins (Stage 3)

- 2026-09-27 — Two PTYs per command: stdin+stdout on one, stderr on another. — A single PTY merges
  the streams; a plain pipe for stderr would make programs (git progress, coloured errors) see a
  non-tty. Trade-off: stdout/stderr written within the same few ms may reach the view in either order.
- 2026-09-27 — Event loop uses `selectors` over both PTY masters + `os.pidfd_open()` (exit) + a
  self-pipe written by `stop()`. — No polling; timeouts only for 30 ms output coalescing (keeps a
  chatty command from flooding the GUI thread) and stop deadlines. pidfd needs Linux ≥ 5.3.
- 2026-09-27 — Stop: SIGINT → SIGTERM → SIGKILL to the process group, `terminal.stop_grace_s` apart.
  After a normal exit, leftover group members (e.g. `cmd &`) get SIGHUP, like closing a terminal;
  `nohup` jobs survive. — Nothing a command starts outlives it silently.
- 2026-09-27 — PTY slave: `ONLCR` and `ECHO` off, size from the view's columns/rows. — Output keeps
  plain `\n`; nothing is ever typed into the PTY in this stage.
- 2026-09-27 — New input while a command runs is refused (message + the text stays in the input),
  not queued. — A queued command running later in a possibly changed state is surprising.
- 2026-09-27 — Child env: the app's env minus TYPESAFE/ANTHROPIC/OPENROUTER keys and COLORTERM,
  plus TERM=xterm, PAGER/GIT_PAGER/SYSTEMD_PAGER=cat. — Keys loaded from .env later must never reach
  commands; a pager inside the non-interactive view would wait for keys forever; 16-colour TERM
  matches what the view renders.
- 2026-09-27 — ANSI: SGR subset only (reset, bold, 16 fg colours; 256-colour indexes < 16 mapped);
  every other escape stripped. Lone `\r` makes the next text replace the current line. — Enough for
  ls/git/grep colours and progress bars without a terminal emulator.
- 2026-09-27 — Builtins run only for simple lines (no operators, redirection, `$(…)`/backticks); a
  small quote-aware word splitter handles quotes, `$VAR`/`${VAR}`, `~` (also after `=`/`:` in
  assignments) and globs. — `cd x && ls` is left to bash rather than half-emulated; shlex alone loses
  the single/double quote difference needed for `export A='$x'`.
- 2026-09-27 — `cd` is logical (`os.path.normpath`, symlinks kept), like bash's default.
- 2026-09-27 — Handoff: `terminal.handoff_programs` (always) and `terminal.handoff_programs_no_args`
  (only when bare: python, bash, …). Every pipeline/list segment is checked (`ps aux | less`), after
  skipping `VAR=x` prefixes; a segment starting with `sudo` hands off with `--hold` so the output
  stays visible. — Two lists keep the "no arguments" rule in config instead of code; a pager at the
  end of a pipe would otherwise hang the view.
- 2026-09-27 — xfce4-terminal gets `--working-directory <cwd> [--hold] -x <shell> -c <cmd>`; other
  terminals get `-e <shell> -c <cmd>` with the cwd from Popen. Launches use `start_new_session` and
  are reaped on the next launch. — No shell=True; the terminal outlives the app if the app closes.
- 2026-09-27 — `Worker(on_cancel=…)` hook. — The executor blocks in `select()`, not `ctx.sleep()`;
  the hook wakes it via `CommandRunner.stop()` for both the Stop button and window close.

## Detector and openers (Stage 4)

- 2026-09-27 — `detect()` order: builtins → URL → existing path → search prefix → application →
  shell → None. Verbs `open/show/visit` and `open/launch/start` are claimed up front; an unresolved
  `open X` returns None instead of falling to the shell. — On this Pi `/usr/bin/open` is xdg-open, and
  `look`/`who` are real commands: without claiming verbs, `open Firefox` or `look up x` would run.
- 2026-09-27 — Shell decisions carry `source="user"`; everything else `source="detector"`. — The command
  text is exactly what was typed; Stage 5's origin-aware policy keys on it.
- 2026-09-27 — `RouteDecision` is `strict`, `extra="forbid"`, frozen, with per-intent required fields;
  url targets must be http(s). — The same model will validate Jev/generator output; strict mode still
  accepts enum strings from JSON (`model_validate_json`).
- 2026-09-27 — Bare domains need a TLD from a curated list that leaves out file extensions (md, py, sh,
  so, rs, pl, zip, mov). An existing path always beats a URL. localhost/IPv4 only with a port or path.
  — `README.md` or `setup.py` must never open a website; a bare IP may be a ping target.
- 2026-09-27 — Bare paths (no verb) are opened only if they exist, aren't executable files and their
  first word isn't a command on PATH. Verb forms also try `~/X` and a case-insensitive name in cwd,
  then home; a path-like argument that doesn't exist gives `not found: …`, never a guess. — A folder
  named `git` must not hijack `git status`; `./script.sh` runs; `open downloads` finds `~/Downloads`.
- 2026-09-27 — Prose heuristic (`looks_like_prose`): after the program, tokens with flags, paths,
  globs, digits, quotes, operators, existing paths, ≤2-char words or a known subcommand are
  shell-like; alphabetic words are "plain". Prose if the input ends with `word?`, or ≥2 plain words
  include a stopword, or ≥3 plain words include a Capitalised one, or 3 plain words in a row. Programs
  that take names (ls, cp, grep, …) or a known subcommand (`apt install`) only use the stopword/`?`
  rules; free-text programs (echo, printf, …) are never checked. — `find Raspberry Pi Python
  tutorials` is prose and `find . -name '*.py'` is shell; `apt install htop vim curl git` stays shell.
  When unsure, the line is left to Jev rather than run: a missed command is a retype, a sentence
  run as a command could do damage.
- 2026-09-27 — Program names containing `/` are resolved against the session cwd, not with
  `shutil.which`. — `which("./x")` checks the process cwd, which differs from the session's after `cd`.
- 2026-09-27 — App registry = config aliases (only if the command is installed) + `.desktop` entries
  from `$XDG_DATA_HOME/applications` and `$XDG_DATA_DIRS/*/applications` (one directory each, not
  recursive), matched by Name, file id, or a first word that only one app has (`brave`). Hidden,
  NoDisplay, Terminal=true and uninstalled (TryExec/Exec) entries are skipped. Desktop apps start with
  `gio launch <file>`. The index (~100 files, ~80 ms cold) is built on a worker at startup. — Covers
  apps without aliases; `gio` handles Exec field codes correctly.
- 2026-09-27 — `open_path` refuses executable files and `.desktop` files; `open_url` only takes
  http(s). All launches go through `openers.spawn_detached` (own session, no stdio, no shell, reaped
  later). — xdg-open must never run code; one place to mock in tests (autouse conftest fixture).
- 2026-09-27 — Config: `browser.opener` → `browser.command` (null = xdg-open; `fallbacks` only when
  xdg-open is missing); `search.engine_url` → `search.engine` + `search.engines`
  (duckduckgo/google/bing/brave, https only); prefixes have no trailing spaces. — Named engines are
  easier to switch; no user config existed yet, so nothing breaks.
- 2026-09-27 — `which` lookups are injectable and resolved per call (`which_fn=None` →
  `shutil.which`). — Tests control what counts as installed; results don't depend on this Pi.

## Security policy (Stage 5)

- 2026-09-27 — `validate(command, origin, ctx, ai_risk_hint=False)` is the only gate into the shell;
  `MainWindow.run_shell` calls it for every command, typed ones included. Verdict = the maximum over
  every finding (allow < confirm < block). `ai_risk_hint` is a bool (thresholds stay in
  `ai/jev_questions.py`) and can only raise allow → confirm. — The policy has to be final: no
  argument, config value or AI field can lower a verdict.
- 2026-09-27 — The walk records every `command` node, including inside pipelines, lists, subshells,
  `{ }`, if/for/while/case, function bodies, `$( )`, backticks, `<( )` and unquoted heredocs, and it
  unwraps `sudo/doas/pkexec/su -c`, `command/builtin/exec/env/nice/nohup/timeout/stdbuf/ionice/
  setsid/time/xargs/watch/coproc`, `sh|bash|zsh|dash -c STR` and `eval` (strings re-parsed, depth
  ≤ 4), plus `find -exec` commands. — `"r""m" -rf /`, `sudo bash -c 'rm -rf /'` and
  `find / -exec rm {} +` are all the same command.
- 2026-09-27 — Words are evaluated like bash would: quotes and escapes removed, `$'\x72m'` decoded,
  `~` and `$VAR`/`${VAR:-x}` expanded from the **session env**, with unset → "". Assignments earlier
  on the line (`X=/; rm -rf $X`) and `cd`/`pushd` are tracked in order, scoped to subshells and
  pipeline stages. Anything else (`$(…)`, `$1`, arithmetic, brace expansion, `~otheruser`, cwd
  after `cd $X`) counts as *computed*. — The session env is exactly what the child gets, so
  `rm -rf "$UNSET/"` is `rm -rf /`. A computed target can't be proven protected, so it is left to
  the confirm rules instead of guessing.
- 2026-09-27 — A computed command name or script body (`$(echo rm) -rf /`, `bash -c "$1"`):
  user → confirm, **AI → block**. — The spec says AI "else confirm", but AI output with an
  obfuscated command name is never legitimate and a person can't review what it will run.
  Unparseable AI text and AI text with control characters are also blocked; for the user they need
  confirmation. Empty AI proposals are blocked.
- 2026-09-27 — When tree-sitter reports an error, a fallback scan (regexes + `shlex` tokens per
  `; | &` segment) still runs the hard-block rules. — `echo "unterminated; rm -rf /` must not
  slip through as "just confirm".
- 2026-09-27 — Protected paths: `/`, `~`, `/home`, `/root`, `/etc`, `/usr`, `/boot`, `/boot/firmware`,
  `/bin`, `/sbin`, `/lib*`, `/var`, `/opt`, `/srv`, `/dev`, `/proc`, `/sys`, `/run`, `/mnt`,
  `/media` + `security.protected_paths`. A recursive rm/chmod/chown target is blocked if it equals a
  protected path, is an **ancestor** of one, or is a glob whose directory part is one (`/*`, `~/*`,
  `/e*`, `*` in ~). Paths are normalised with `posixpath.normpath` against the command's cwd, with
  **no realpath**. — validate() must do no I/O. A descendant (`rm -rf /etc/nginx`) only needs
  confirmation: sometimes intended, and it needs sudo anyway.
- 2026-09-27 — `find <protected root> -delete` (or `-exec rm/shred/unlink`) is blocked only
  without a narrowing predicate (`-name`, `-path`, `-mtime`, `-size`, …). — `find / -name '*.pyc'
  -delete` is a real cleanup; `find / -delete` is not. With a filter it is confirm (`find -delete`
  rule) for the user.
- 2026-09-27 — Writes to `/boot/…` are hard-blocked when done by redirect, `tee`, `dd of=`,
  `cp/mv/install/rsync/ln` destination, `rm`, `sed -i` or `truncate`; editors (`nano`, `vim`) are
  not. — The spec asks to block writes to /boot/firmware. This also blocks the common Pi idiom
  `echo … | sudo tee -a /boot/firmware/config.txt`: edit with `sudo nano` (external terminal)
  instead. Relaxing this later is a policy change, so ask first.
- 2026-09-27 — Disk devices: `^/dev/(sd|hd|vd|xvd)[a-z]`, `mmcblk\d`, `nvme\d`, `md\d`, `dm-\d`,
  `loop\d`, `/dev/disk/`, `/dev/mapper/` + `security.block_device_patterns`, blocked as a write
  target (redirect, `dd of=`, `tee`, `cp/mv` destination, `shred`). mkfs/mkfs.*/mke2fs/mkdosfs/
  mkntfs/mkexfatfs are always blocked; `mkswap` is not (swap files are normal on a Pi). Reading a
  device (`cp /dev/sda disk.img`) is fine.
- 2026-09-27 — Fork bomb = a function whose body calls itself through `|` or `&` (plus a text regex
  for the fallback). Download-to-shell = `curl|wget` in an earlier pipeline stage and
  `sh/bash/zsh/dash/ksh/fish/source/./eval` in a later one, or a shell/eval/source whose argument
  is a substitution containing curl/wget. `curl … | python3 -m json.tool` is allowed. — Target the
  real pattern without blocking everyday piping.
- 2026-09-27 — Confirm/allow/deny lists are **config patterns** (`patterns.py`):
  `program [word…] [-x] [--long] [-single] [$]  # reason`. `-x` matches inside short clusters,
  `--long` also matches `--long=…` and GNU abbreviations of ≥3 letters, and `$` means no more
  positionals. Matching is asymmetric: confirm/deny words may appear **anywhere in order**
  (`git -C x reset --hard`), allowlist words must be the **leading positionals**
  (`git -C x status` ≠ `git status`). — Each direction fails safe, and the lists stay tunable
  without code changes. Defaults live in `patterns.py` and are mirrored in default.yaml (an
  existing test keeps them equal).
- 2026-09-27 — Code rules that need argument semantics: `pip`/`pip3`/`python -m pip install` outside
  a venv (no `VIRTUAL_ENV`, `which` doesn't resolve under it, `--user` or
  `--break-system-packages`), and `kill -9/-KILL/-s KILL` targeting PID 1, 0 or a negative PID (a
  group, or `-1` = every process). Commands run per item by `xargs`/`find -exec` that delete need
  confirmation. — Patterns can't express these.
- 2026-09-27 — AI allowlist: `env`/`printenv` are **not** on it, `git branch` is `git branch $`
  (a name argument creates a branch), and `hostname $` likewise. AI commands also need confirmation
  for any wrapper, `VAR=x` prefix, variable assignment, write redirect (only `/dev/null` and fd dups
  are fine), substitution, `&` or function definition. — The session env drops our API keys, but
  other secrets in the environment would still be printed into the view.
- 2026-09-27 — The GUI shows blocked commands in the same dialog (title "Command blocked", reasons,
  a single Close button) as well as a `blocked: …` line in the output. The dialog is opened with
  `open()` (window-modal) and answered through `finished`. Enter/Return always rejects, even with
  focus on "Run once": approval takes a click, or Space on a focused button. Control and invisible
  Unicode characters are shown as `\uXXXX` in the command view. Cancel puts the command back in the
  input. — No nested event loop (`exec()`) on the GUI thread; what you read is what runs.
- 2026-09-27 — After approval, `result.privileged` (sudo/doas/pkexec/su anywhere in the parse, e.g.
  `(sudo ls)`) as well as `executor.handoff_reason` route the command to the external terminal, with
  hold=True. — `handoff_reason` only looks at segment starts; the parse is authoritative.

## History and conversation context (Stage 9)

- 2026-09-29 — A turn = one submitted line (`history.Turn`): redacted input, route + source,
  the command that actually ran when it differs from the input (AI proposals), and a
  `ResultSummary` (exit code, first/last 3 output lines capped at 200 chars and redacted, line
  count, files the output listed, things opened, a note such as "blocked"/"cancelled"). Full
  output is never kept anywhere. — Enough for "open the main one" / "delete those" without
  holding (or sending) output.
- 2026-09-29 — The turn is open until the next submit (or window close), then appended to
  `history/turns.jsonl` on the worker pool (rotated to `.1` past 1 MB; files 0600, dir 0700).
  — Many paths fill in a turn asynchronously (Jev, generator, confirm dialog, command end); closing
  it at the next submit avoids a "turn finished" hook on every path. The app does not reload old
  turns into a new session's context (a fresh window starts with no conversation).
- 2026-09-29 — Listed files: the command's worker splits the first 300 output lines on whitespace
  and keeps words that exist relative to the command's cwd (≤40; `ls -F` marks, quotes and `./`
  trimmed). The stat calls run in the command's worker, never on the GUI thread. — Covers `ls`,
  `ls -l`, `find`, `grep -l` output without parsing each tool. Names with spaces are missed.
- 2026-09-29 — AI context (`context.recent_turns`): the last `history.context_turns` (5) turns
  before the current one, as `RecentTurn` summaries, newest kept first and the oldest dropped (or
  shrunk: fewer files → no excerpt → bare request) until the JSON fits `history.context_chars`
  (1500). Output excerpts are omitted when `privacy.output_chars` is 0, file names when
  `privacy.share_filenames` is false, and names are relative to that turn's folder unless
  `privacy.share_paths`. Jev gets them as `recent_turns` in the state; target resolution gets only
  `recent_requests` (the request texts); the generator gets `recent_turns` in its JSON; ask_ai
  answers get them after the output block. Empty history → the field is left out entirely. — The
  budget keeps Jev/LLM requests small on a Pi, and the privacy switches keep their meaning.
- 2026-09-29 — Candidate boost: files/folders recent turns listed or opened (`RecentPath`, newest
  turn first) are gathered **first** (source `history`, ≤ a third of `max_candidates`), labelled
  "listed by the previous request" / "opened by a request N turns ago", and deduped against the
  folder scan. They must still exist, match the intent's kind and the type words, and dotfiles
  still need asking. — Jev still picks by opaque id from real paths; the boost is order + label,
  not a score, so there is nothing for AI to invent.
- 2026-09-29 — The Jev intent setting and the target instruction mention `recent_turns` /
  `recent_requests` (so QUESTIONS_VERSION changed: calibration data before and after stays apart).
- 2026-09-29 — (Superseded 2026-10-19: recall now lives in the shell's history file.) Command
  recall is saved to `history/commands` one redacted line per command (≤
  `history.max_commands`, trimmed on load), appended on the worker pool when the input adds an
  entry. Loaded once at window start (a small read). In-session recall stays unredacted, like
  bash. — A reloaded `[REDACTED]` line won't work if re-run, which is the point.
- 2026-09-29 — `history.persist` (turns) and `history.save_commands` (recall) are separate
  switches, both on by default; the files are local, redacted and user-only. — Recall without a
  turn log (or the reverse) are both reasonable choices.

## UX, chooser, settings, status (Stage 10)

- 2026-09-29 — Confidence is shown as a percentage (`93%`, Stage 10 spec); the decision block is
  `[AI] intent: <jev option> · 93%` + indented detail lines, and a single compact line when
  `ui.show_decisions` is false. Chosen over a collapsible widget: the output is a plain-text view,
  and one line is what "collapsed" would show anyway. The proposal line (the command that may run)
  is never hidden.
- 2026-09-29 — Low-confidence chooser options are ranked by Jev's probabilities (Cancel last).
  "Open URL" / "Launch app" are only offered when the text contains a URL (`detector.find_url`) or
  names an installed app (`detector.find_app`: the words after a verb, the whole text, then single
  words ≥ 3 chars) — an option that can't do anything is noise. Added "Have AI write the command"
  (Jev's shell_request) next to "Run as shell command": for prose, running the raw text is rarely
  what was meant, and the plan's list has no generator entry.
- 2026-09-29 — "Run as shell command" runs exactly the typed text with origin **user**: the user
  typed it and explicitly picked it; security.validate still applies (e.g. `shutdown` asks).
- 2026-09-29 — "Open file…" opens a QFileDialog in the cwd rather than a candidate list: without
  Jev's ranking a gathered list has no useful order, and the picked path still goes through
  `open_path` (refuses executables).
- 2026-09-29 — Number keys 1–9 pick from the open chooser only when the input is empty, so digits
  still type normally once you start a line. Caveat: a command starting with a digit typed while a
  chooser is open picks instead — start the line with a space (or send any request first; each
  new request closes the chooser).
- 2026-09-29 — Choosers now expire once used (the target chooser used to stay live). — One pick
  per chooser matches the action choosers and avoids opening several things from stale lists.
- 2026-09-29 — Message colours: red = something failed (router errors, blocked, opener/executor
  errors, answer cut short); amber (new `OutputKind.WARNING`) = degraded but usable (AI routing
  unavailable, No AI generator available, AI generator unavailable / Ollama not running, busy);
  grey = notes, decisions and choosers; purple = AI proposals and answers. A generator call that
  finds no provider at all now shows "No AI generator available." + the chooser (like the Jev path).
- 2026-09-29 — Status bar entries come from results the app already has (Jev answers, proposals,
  answer headers, generator errors' attempts); no status request is ever sent to Jev, OpenRouter
  or Claude. Ollama (local, only when enabled) is probed on the worker pool on show and by a 60 s
  timer that stops while the window is hidden; `Generator.ollama_status()` returns None when off,
  so nothing connects.
- 2026-09-29 — Settings are saved by `config.save_user_settings(dotted changes)`: validate merged
  config first (nothing written on error), drop values equal to the defaults, keep the user's other
  keys, atomic write. The file is rewritten with `yaml.safe_dump`, so hand-written comments in it
  are lost (the header says so). The write is on the GUI thread: a tiny local file on a click.
  Font/theme/scrollback aren't in the dialog (they need a restart).
- 2026-09-29 — Settings covers the plan's list; "default apps" = browser command and the terminal
  for full-screen programs. App aliases stay YAML-only (a map, awkward in a form).
- 2026-09-29 — Config validation added for `ollama.host` (http(s) URL), `ollama.model`,
  `terminal.shell` / `handoff_terminal` (non-empty) — the dialog can now produce these values.
- 2026-09-29 — Tab completion runs on the worker pool (directory reads can hang on slow mounts)
  and is applied only if the input and cursor are unchanged. Executables are cached per PATH and
  re-read when a PATH directory's mtime changes. Directories stop at 5000 entries.

## Install, run and launcher (Stage 11)

- 2026-09-29 — `install.sh` writes `~/.config/somaari-terminal/config.yaml` as a *commented-out* copy of
  `config/default.yaml`, not a live copy as the plan said. — User lists replace the defaults
  (they don't merge), so a live copy would freeze today's `security.user_confirm`,
  `ai_readonly_deny`, etc., and later safety fixes in `default.yaml` would never apply. The
  commented copy still shows every option; uncommented lines become real overrides.
- 2026-09-29 — `run.sh` does not source `.env`, although the plan says it "loads .env". — The app
  already loads the three API keys itself at start (`envfile.load_api_keys`, python-dotenv).
  Sourcing would run `.env` as shell code and export all of its entries, so they would reach every
  command the terminal runs (`session.py` strips only the three known keys). Keys set in the
  environment still take precedence.
- 2026-09-29 — `pip install -e .` (editable): `config/default.yaml`, `prompts/` and the icon are
  read from the checkout (`DEFAULT_CONFIG_PATH`), so the checkout *is* the install; `git pull` +
  `./install.sh` upgrades. `--dev` adds pytest/ruff; `--skip-pip` re-runs only the setup steps.
- 2026-09-29 — `install.sh` computes XDG dirs in bash (`${XDG_CONFIG_HOME:-$HOME/.config}` …), the
  same rule platformdirs uses on Linux, so `uninstall.sh` works without the venv. Missing-key
  names come from `envfile.missing_api_keys()` in the venv (same parser as the app; values never
  printed).
- 2026-09-29 — `.desktop`: `Exec` is the absolute `run.sh` path computed at install time, quoted
  and escaped per the Desktop Entry spec only when it has special characters; `Icon` is the
  absolute path of `assets/somaari-terminal.svg` (nothing copied into icon themes, so uninstall has one
  file to remove). `StartupWMClass=somaari-terminal` matches `setDesktopFileName`. A marker line
  `X-Somaari-Terminal-Installer=install.sh` lets `uninstall.sh` refuse to delete an entry it didn't write.
- 2026-09-29 — An existing `.env` with loose permissions gets a warning, not a `chmod`: the
  installer only sets modes on files it creates.
- 2026-09-29 — `uninstall.sh` asks (y/N) before removing config and data; with no terminal it
  keeps them. `--yes` / `--keep-data` for non-interactive use. It never touches the checkout,
  `.venv` or the repo `.env`, and deletes only directories named `somaari-terminal`.
- 2026-09-29 — The window uses the same SVG via `QApplication.setWindowIcon` (Qt's SVG image plugin
  ships in PySide6-Essentials) so the panel/taskbar icon matches the menu.
- 2026-10-23 — `install.sh --slim` (opt-in) deletes the PySide6 files the app never loads,
  via `scripts/slim_qt.py`: 254 → 95 MB. — There is no smaller PySide6 wheel. Essentials still
  ships Designer, Linguist, QML/Quick and build tools (`lupdate` alone is 45 MB). It uses a
  fixed denylist, not a keep-list, so unknown files stay. Kept on purpose: QtTest (pytest-qt),
  Svg (window icon), OpenGL/EGL/Wayland/XCB libs (platform plugins) and ICU (QtCore). Files are
  moved aside first. Nothing is deleted unless (a) ldd shows no kept library or plugin newly
  missing a dependency (the virtual-keyboard plugin's lib was already absent upstream, so only
  new gaps count) and (b) an offscreen QApplication starts and renders an SVG. Otherwise the
  files are put back. Opt-in, not default, because pip's RECORD no longer matches the files;
  a `.venv/.somaari-slim` marker re-applies it after each pip run (not with `--skip-pip`, since
  nothing was reinstalled). A test runs ldd over the real venv so a PySide6 upgrade that links
  a kept file to a removed library fails CI.
- 2026-10-23 — Not done: `PYDANTIC_DISABLE_PLUGINS=__all__` at startup. Measured at ~5 ms of ~400 ms
  (pydantic imports `importlib.metadata` anyway; only the entry-point scan is skipped). Not worth
  setting an env var that would then have to be kept away from the user's commands.

## Performance (Stage 12)

- 2026-09-29 — `--profile` logs through the `somaari_terminal.profile` logger (stderr and the app
  log, both redacted) and prints only phase/step names, route labels and numbers, never the
  typed text. When the flag is off every hook returns early. Startup times count from process
  start (`/proc/self/stat`), so interpreter and import time are included. `/proc` is read with
  fallbacks, so profiling.py works on other systems, just with less information.
- 2026-09-29 — `WorkerPool.start` passes `worker.run` (a callable) to `QThreadPool`, not the
  `Worker` runnable. PySide6 keeps a reference to every runnable given to `start()` for the
  pool's lifetime, so every job and everything its closure captured leaked. After `done`,
  `Worker.release()` drops the job and `deleteLater()`s its signals object; that breaks the
  worker ↔ lambda-slot cycle, which runs through C++ where Python's GC can't see it. The pool's
  own `done` slot is connected last, so the caller's slots still run first.
- 2026-09-29 — The in-memory Up/Down recall is capped at `history.max_commands` like the saved
  file (at least one entry, even when set to 0).
- 2026-09-29 — Startup was left alone: the median is under 2 s cold and warm, and ~450 ms of the
  remaining time is X/xfwm4 mapping the window, with the app idle (see docs/PERFORMANCE.md).
- 2026-09-29 — `scripts/perf_bench.py` uses throwaway XDG dirs, never approves a confirmation,
  and makes network calls only in its `ai` mode. For "cold" start it evicts the app's files with
  `posix_fadvise(DONTNEED)` instead of `drop_caches`, because no sudo is allowed in project
  scripts.
- 2026-09-29 — Acceptance tests drive the real `MainWindow` (not router.route + security in
  isolation), because the Part E messages, choosers and "only after the user picks" rules live
  in the GUI flow. Execution is recorded, not performed: `start_command`, `launch_in_terminal`
  and `spawn_detached` are replaced and `security.validate` is wrapped to record verdicts, so
  rows like `run docker ps` never touch the real system.
- 2026-09-29 — Part E's "No generator (… allow_cloud off …)" row can't produce "No AI generator
  available.": Jev is a cloud service, so `privacy.allow_cloud: false` stops routing first ("AI
  routing unavailable …"). Kept as is (cloud off must mean no cloud calls at all); the test
  documents it. The no-key case does show the Part E message.
- 2026-09-29 — Ollama down with no other generator: the Jev job already probes the generators
  (`Generator.available()`), so it also returns the cached `ollama_status()` and the window shows
  "Ollama not running (<url>)." above the no-generator chooser. No extra request.
- 2026-09-29 — `scripts/calibrate.py` uses only decisions made with the current
  `QUESTIONS_VERSION` by default (other wordings answer differently), the latest decision per
  input, and never suggests thresholds below 0.5 (the confidence-gated routing floor). act = the
  lowest threshold with ≥ 95 % precision over ≥ 10 labelled requests; ask = the lowest threshold
  where Jev's top pick in the chooser band is still right ≥ 50 %. All tunable by flags; it prints
  a config snippet and edits nothing.

## Interactive commands: sudo in the window (2026-10-04)

- 2026-10-04 — sudo/doas/su run in the PTY view and ask for the password there; this replaces
  the 2026-09-27 "privileged → external terminal (hold)" rule. — A second window made debugging
  and screenshots awkward. The policy check and confirmation before dispatch are unchanged;
  `terminal.privileged_in_handoff: true` restores the old routing.
- 2026-10-04 — The stdout PTY is the command's controlling terminal (`TIOCSCTTY` in `preexec_fn`
  after setsid) and is in cooked mode (ECHO + ICANON). — sudo reads its password from /dev/tty and
  refuses without one; cooked mode gives terminal echo for typed lines and Ctrl+D as EOF. The
  preexec function is a single ioctl (no Python locks), which is the safe use of preexec_fn.
- 2026-10-04 — While a command runs, Enter writes the line to the PTY master (`write_input`)
  instead of routing it (it used to print "busy"); no prompt echo, history, recall, completion or
  turn. Lines typed before the PTY exists are buffered. Ctrl+D on an empty line sends `\x04` while
  a command runs, else closes the window. ROUTING/THINKING still say "busy".
- 2026-10-04 — Password prompt = slave termios with ECHO off and ICANON on (read via `tcgetattr`
  on the master after each output flush, plus every 0.2 s only while a prompt is open, to notice
  it ending silently). The input switches to a masked field that never reaches history, logs or
  turns. — sudo/su/passwd/`read -s` turn echo off before printing the prompt; raw mode (both off,
  e.g. sudo's `use_pty` relay) is not a prompt, so apt's output keeps a normal input line.
- 2026-10-04 — `handoff_reason` looks through sudo/doas/pkexec and their options (reusing
  security's option table): `sudo nano …`/`sudo -u root htop` still hand off because the view is
  not a VT emulator. Interactive root shells (`sudo -i/-s`, bare `su`/`pkexec`, `doas -s`) also
  hand off: what is typed into them would skip the policy check.
- 2026-10-04 — sudo asks for the password on every command. — Each command gets a new PTY and
  session, and sudo's timestamp is per tty/session; stricter than one long-lived terminal.
- 2026-10-04 — ConfirmDialog keys: Alt+R = "Run once", Alt+C (or Esc) = Cancel/Close, shown as
  underlined mnemonics and also handled in keyPressEvent (offscreen tests never activate the
  window, so Qt shortcuts alone can't be tested). Focus stays on Cancel and Enter still rejects.
  — A two-key chord is deliberate, unlike a reflex Enter; the blocked dialog ignores Alt+R.
- 2026-10-04 — tests/conftest.py `no_privileged_commands` makes any test that would really run
  sudo/doas/pkexec/su fail; GUI tests record `start_command` instead. — Passwordless sudo is common
  on a Pi, and `sudo reboot` is a test input.

## Versioning (2026-10-04)

- 2026-10-04 — Every push goes through `scripts/ship.py`: patch bump, a "Version X.Y.Z" commit
  holding only pyproject.toml and `__init__.py`, then push; `minor`/`major`/`X.Y.Z` on request; no
  automatic tags. — A pre-push hook can't add a commit to the push in progress, and a CI bump
  commit would have to be pulled back. The same script (identical file) is used in somaari-disk.
- 2026-10-04 — The bump commit also sets the README's shields.io badge
  (`img.shields.io/badge/version-X.Y.Z-…`) to the new version, whatever it showed before. With no
  README or no badge it is skipped, so the script still works unchanged in somaari-disk. — The
  badge was edited by hand and went stale (it said 0.1.0 at 1.0.0); the bump knows the version.

## Side panel: History + Favourites (2026-10-04)

- 2026-10-04 — A right-hand QDockWidget (no title bar, not movable or floatable) with History and
  Favourites tabs; Ctrl+B and a checkable "Panel" button toggle it, and `ui.side_panel` remembers the
  choice (saved via `save_user_settings` on the worker pool). History = `CommandInput.history`
  newest first, de-duplicated, at most `history.panel_commands` (50). — Chosen with the user from a
  mock (right side; click inserts, double-click/Enter runs).
- 2026-10-04 — A panel row never runs anything itself. Double-click/Enter put the text in the
  input and call `CommandInput.submit()`, so it is recalled, routed, policy-checked and confirmed
  exactly like typed input. While a command is running and takes input, rows are neither inserted
  nor run (the text would go to that command's stdin). While routing/thinking, they are only
  inserted.
- 2026-10-04 — Favourites live in `~/.local/share/somaari-terminal/favourites.json`: a JSON list of
  `{name, command}` (pydantic, extra fields forbidden), 0600 in a 0700 dir. It is loaded once and
  rewritten whole from a versioned snapshot on the worker pool, so an older snapshot never
  overwrites a newer one. — It is small user data, not config: the settings dialog rewrites
  config.yaml without comments. No database.
- 2026-10-04 — A favourite whose command or name redaction would change is refused, not saved
  redacted; commands containing `[REDACTED]` (recalled from saved history) are refused too. — A
  redacted command no longer works, and secrets are never persisted. Load drops rows that fail
  the same checks.
- 2026-10-04 — The window stylesheet is applied before any child widget is created. — Layouts
  cached size hints computed without it, so the panel's button row (style default ~80 px per
  button) forced a 436 px panel and widened the window.
- 2026-10-04 — Keyboard-only use. Main buttons have mnemonics (&Run, &Stop, Se&ttings, &Panel →
  Alt+R/S/T/P), plus Ctrl+, for settings. Ctrl+1/2/3 jump to the command box, History or
  Favourites (opening the panel), and F6/Shift+F6 switch areas. — Tab in the command box is
  completion, so it can't move focus out; F6 is the usual "next pane" key. The panel buttons get
  no mnemonics because Alt+E is "edit the AI's command" and Alt+letter shortcuts beat the input's
  own key handling. They have list keys instead: Enter run, Shift+Enter insert, Insert/`*` ★,
  Insert/F2/Delete/Ctrl+↑↓ for favourites, Menu/Shift+F10 row menu, Ctrl+F filter.
  The full list is in [KEYBOARD-SHORTCUTS.md](KEYBOARD-SHORTCUTS.md); keep it in step with the
  code and `help`.
- 2026-10-04 — Esc is not a QShortcut: lists, filters and buttons leave it unhandled, and it bubbles
  up to `SidePanel.keyPressEvent`. There, a filter with text is cleared; otherwise focus goes back to
  the command box. — A panel-wide shortcut would run before the filter could clear itself. A
  `:focus` accent border (prompt colour) shows where the keyboard is, because the stylesheet
  replaces the native focus frame.
- 2026-10-04 — Row menus are shown via `SidePanel.popup_menu()`. — Tests patch it on the instance;
  patching `QMenu.exec` on the class doesn't reach PySide's C++ method, and a real popup blocks.
- 2026-10-06 — On Python 3.11, PySide6-Essentials is pinned to 6.8.0.x. — From 6.8.1 (still in
  6.11.2) every `QThreadPool.start()` and every `Signal(object).emit(None)` drops one reference to
  `None`; on 3.11 `None` is not immortal, so a long run hits "Fatal Python error: none_dealloc"
  (CI on ubuntu-24.04-arm got 6.8.3 and aborted mid-suite; reproduced in a python:3.11 Debian 13
  container). 3.12+ makes `None` immortal, so the 6.8.x range stays there. The Pi gets 6.8.0.2
  either way. `tests/test_worker.py::test_pool_does_not_leak_none_references` guards the pin.

## Deferred

- Full-screen programs (vim, htop, less, `sudo nano`) inside the window: needs a VT emulator
  (e.g. pyte) behind the output view — a new dependency; they still hand off to xfce4-terminal.
- Live Jev status beyond "last call" (no pinging by design).
- Side panel (2026-10-04): drag-and-drop reordering, favourite folders/tags, import/export,
  per-favourite working directory, clearing history from the panel.
- Stage 10: completion of `$VARS`, `~user`, options/subcommands, after `sudo`; a settings editor
  for app aliases, bookmarks and security lists; font/theme applied without restart; a
  collapsible decision block.
- History (from Stage 9): a `history` view/search of saved turns, clearing history from the app,
  reloading the last session's turns as context, names with spaces in listed output, an answer
  summary for ask_ai turns (the answer text is not kept).
- Detector: XDG user-dir names (`xdg-user-dir DOWNLOAD`, localized folder names), fuzzy
  deterministic matching before asking Jev (e.g. a single case-insensitive name hit).
- Targets (from Stage 7): a second rerank pass (skill-suggestion pattern) if large candidate sets prove noisy; candidates for URLs/bookmarked sites.
- Jev (from Stage 6): per-intent act thresholds, pinning `jev-1.13.0` (after calibrating with real labelled data).
- Acceptance (from Stage 13): live E2/E3 (Jev or the generator returning junk) can't be caused on demand; they stay automated-only. calibrate.py could also check the target-resolution decisions (`kind: target`).
- Executor: typing into a running command (stdin forwarding), resize/SIGWINCH while running,
  managing background jobs, `cd` inside compound commands persisting, `history -c`. Stage 3 hands
  interactive programs off instead.
- Security (from Stage 5): symlink-aware targets (realpath is I/O; `/bin` → `/usr/bin` is not
  followed), shell alias expansion (aliases from ~/.bashrc don't apply to `bash -c` anyway), `sudo -s`/
  `-i` interactive shells are only "privileged" (what you type in them is not checked), pkill/killall
  signal rules, homoglyph detection beyond invisible characters.
- Generator (from Stage 8): an `openrouter.data_collection: deny` privacy option (free providers may log prompts; denying may
  leave no free model — needs a live check); a per-request "explain this proposal" action; pinning a Claude snapshot id.
- Install (from Stage 11): installing the icon into the hicolor theme; a `--system` / multi-user
  install; pip-installing from a wheel instead of editable; auto-upgrade on `git pull`.
- Performance (from Stage 12): the detector treats a leading `env` as a wrapper, so `env | wc -l`
  or a bare `env` goes to Jev instead of running (seen while benchmarking; routing, not speed).
  Also out of scope: trimming glibc malloc arenas after large output, and a startup splash
  (not needed at ~1 s).

## 2026-10-09 Dependabot skips PySide6 past 6.8.x
- Decision: `.github/dependabot.yml` ignores `pyside6-essentials` `>=6.9`; other pip and Actions updates stay on.
- Reason: the 6.8.x cap is for glibc 2.36 (see the PySide6 entry above), and Dependabot opened a PR widening it to `<6.12`. Drop the rule when the target OS moves to Debian 13.

## 2026-10-12 Log files are 0600, log dir 0700
- Decision: both rotating logs use `PrivateRotatingFileHandler` (opens with 0600, fchmods existing files); setup chmods the log dir to 0700 and tightens older `*.jsonl*` files.
- Reason: a security check found logs at 0644 in a 0755 dir while history was already 0600/0700. Redaction is heuristic, so file permissions are the second layer. Fixing on every setup (not just on create) also covers installs from before this change.

## 2026-10-12 pip-audit in CI (separate Audit workflow)
- Decision: `.github/workflows/audit.yml` installs the runtime deps only (`pip install .`, no `[dev]`) and runs pip-audit from its own venv against them (`PIPAPI_PYTHON_LOCATION`). Push, PR, weekly cron. pip-audit is CI-only, not a project dependency.
- Reason: dev tools never reach users, so auditing them adds noise. Weekly because advisories appear without code changes; separate from ci.yml so the cron doesn't rerun the GUI tests. pip and setuptools are upgraded first: Python 3.11's venv seeds setuptools 66.x, which has open advisories and isn't a runtime dependency. No `--strict`: somaari-terminal isn't on PyPI and would always fail it.

## 2026-10-14 Guide screenshots rendered offscreen by a script
- Decision: `scripts/screenshots.py` builds the real `MainWindow` with `QT_QPA_PLATFORM=offscreen`, a throwaway HOME of sample files, user/host shown as `pi@raspberrypi`, and the test fakes for Jev and the generator (fake keys, no network); launches are recorded, not run. Dialogs are composited onto the dimmed window. Output: `docs/images/*.png`.
- Reason: screenshots from the live desktop would show this Pi's user, host, files and real AI calls, and drift as the UI changes. A script re-renders them all in seconds, needs no display, and a test keeps it working. Trade-off: no window frame, and fonts are whatever fontconfig gives the offscreen platform.

## 2026-10-16 About section from somaari-common
- Decision: new dependency `somaari-common @ git+https://github.com/ashwinkrpi/somaari-common#subdirectory=python` (standard library only, tiny, unversioned, tracks `main`). `about.py` adds the app's version, build stamp, XDG paths and AI names, then uses its `collect`/`as_text`. Key dependencies reported: PySide6-Essentials, pydantic, typesafe-sdk, anthropic, tree-sitter. AI provider/model list the generator providers in the order they are tried (Ollama only when `ollama.enabled`) plus TypeSafe Jev when routing is on, and `; cloud off` when `privacy.allow_cloud` is false. Names only, never keys or hosts.
- Reason: ABOUT_SPEC.md makes developer info and the debug fields shared across all somaari apps, so they are never retyped here. Trade-off: installing now needs GitHub reachable (pip fetches it from git), and `main` can change under us; re-run install.sh to pick up changes.
- Decision: one version source, `somaari_terminal.__version__`; pyproject has `dynamic = ["version"]`. ship.py updates `__init__.py` only when pyproject is dynamic (still supports the two-file layout).
- Reason: `importlib.metadata` would read the editable install's metadata, which goes stale after a bump until reinstall; `__version__` is always current.
- Decision: build commit/date are stamped by install.sh (`scripts/stamp_build.py` → git-ignored `src/somaari_terminal/_build_info.json` with version, 12-char commit, UTC date). A stamp whose version differs from `__version__` is ignored (`dev`/`unknown`).
- Reason: install.sh is this app's build step. Every push bumps the version, so a `git pull` without reinstalling would otherwise show the old commit; ignoring it shows `dev` rather than a wrong commit.
- Decision: `--about` text is wrapped to 80 columns. The "Copy debug info" block is exactly the spec format, one line per field, so long values (key_dependencies, ai_provider) are not wrapped there.
- Reason: the spec fixes the copied format for pasting into issues; wrapping it would break parsing.
- Decision: in the app, `about copy` uses QClipboard; only the CLI uses wl-copy/xclip/pbcopy/clip.exe (`openers.copy_to_clipboard`, needs WAYLAND_DISPLAY/DISPLAY respectively).
- Decision (2026-10-16): the About button and F1 submit `about` / `help` through the same path as a double-clicked panel row (echoed, added to history, routed). About prints into the output; there is no About dialog.
- Reason: ABOUT_SPEC §1 asks for an About item in GUI apps; reusing the typed path keeps one code path (turn tracking, busy handling) and the output view already renders the About block and its links. Alt+A and F1 were unused.

## 2026-10-16 Per-user bin dirs added to the command PATH
- Decision: `session_env` prepends `~/.local/bin` and `~/bin` to PATH if they exist and are missing (same rule as Debian's ~/.profile). Nothing else from shell rc files is imported.
- Reason: the Twister OS XFCE session starts without reading ~/.profile, so a menu-launched app had no ~/.local/bin and tools installed there (uv via its installer, pipx) failed. Sourcing rc files would run arbitrary shell code at startup; adding two well-known dirs is predictable.

## 2026-10-19 Secret guard before any AI request
- Decision: when `redact.has_secret(text)` (redact_text would mask something), `router.secret_guard` stops the request before Jev and the generator and shows a local-only chooser: run as typed (user origin, policy-checked), edit, cancel. No web search option either. Jev state requests are now redacted as well (they were sent raw; only the generator redacted).
- Reason: a `! gh secret set <deploy-hook URL>` line went to OpenRouter. Redaction alone is not enough: anything redact.py misses would leave the machine, and a masked request still gets a command built around it. Lines the detector already recognises as shell commands are unchanged (never sent to AI).

## 2026-10-19 Webhook and signed URLs are redacted
- Decision: mask everything after a `/webhook(s)/`, `/hook(s)/`, `/webhook-test/`, `/deploy_hooks/` path segment or a `hooks.<host>/` host, and `sig` / `signature` / `X-Amz-Signature` / `X-Goog-Signature` query values.
- Reason: the token in those URLs is often a UUID, which the random-token heuristic deliberately skips (git hashes, UUIDs). A repo path containing `/hooks/` may be masked too; masking a harmless value beats leaking a deploy hook.

## 2026-10-19 Recall and History panel come from the shell's own history file
- Decision: `shell_history.py` finds the login shell (passwd entry, else $SHELL) and its file: `history.shell_history_file`, else $HISTFILE, else the last `HISTFILE=` in the shell's rc files, else the default (zsh ~/.zsh_history/.histfile, bash ~/.bash_history, fish $XDG_DATA_HOME/fish/fish_history, tcsh ~/.history, ksh ~/.sh_history, mksh ~/.mksh_history; sh/dash none). Recall and the panel show it, re-read on change through QFileSystemWatcher (inotify, no polling). Commands that run (user or AI, after policy and confirmation) and shell builtins are appended in the shell's format (zsh EXTENDED_HISTORY + metafied bytes, bash `#time` lines when the file uses them, fish `- cmd:`, tcsh `#+time`), redacted, with one O_APPEND write. ksh/mksh files are binary: read best-effort, never written. A line typed with a leading space is not saved (HIST_IGNORE_SPACE). Natural-language requests stay in this session's Up/Down recall but are never written. `history/commands` is no longer read or written (an old file is left in place).
- Reason: the user removed a leaked line from ~/.zsh_history and it stayed in somaari-terminal's own copy; one source of truth means a deleted line is gone everywhere, and the user chose to have somaari-terminal write back to it like a real terminal. Reads take the writer's lock and include still-queued commands, and a read started before the latest command ran is discarded and redone, so the panel never drops a command that just ran.
- Multi-line history entries are shown and recalled as one line (the input is a QLineEdit).

## 2026-11-11 The input flow lives in controller.py, behind a front-end Protocol
- Decision: the submit → route → Jev → chooser/generator → policy → confirm → dispatch flow moved from `gui/main_window.py` into `controller.py`, which imports no Qt. The window implements `controller.FrontEnd` and keeps only widgets, dialogs, the worker pool, the Ollama timer and the history-file watcher. Blocking work is passed to the front end as a `Job` (function + callbacks); the GUI runs it on its `WorkerPool`, a line-mode front end can run it inline. The controller never starts a thread, timer or event loop. `OutputKind`, `format_prompt` and `display_path` moved to `output.py` (re-exported from `gui/terminal_view.py`).
- Reason: a second front end (the headless CLI, Stages 16–17) must reuse the same routing and security path rather than copy it. One code path means a command can't reach the shell around `security.validate` in either front end.
- `MainWindow` keeps its old attribute names (`jev`, `generator`, `turns`, `run_shell`, `start_command`, …) as thin pass-throughs, so scripts/screenshots.py and the GUI tests are unchanged. Approved commands still start through `FrontEnd.start_command`, which is where each front end attaches its own input handling.
- Test note: the GUI flow tests stayed in tests/test_gui.py (they are what proves the window behaves the same); tests/test_controller.py covers the same flow through a fake front end with no Qt, instead of moving them.

## 2026-11-11 Headless CLI: stdlib readline, line mode, no TUI
- Decision: `cli.py` is a line-mode prompt on the stdlib `readline` (editing, Up/Down, Ctrl+R, Tab through `completion.py`). No prompt_toolkit, Textual, curses, rich, fzf or text-mode browser; no new dependency at all. It starts with `--cli`, or by itself when no display is set (`app.has_display()`), and never imports Qt (tested in a fresh interpreter).
- Reason: the Pi is short of RAM and the CLI is for SSH sessions. A full-screen TUI would need a dependency, redraw work and its own key handling; a prompt needs none of that. Measured: 0.28 s to the prompt and 34 MB RSS against ~1 s and 90 MB for the window (docs/PERFORMANCE.md).
- Jobs run inline on the main thread (the controller's `Job` hand-over makes that a front-end choice), so there are no worker threads, timers or polling; the prompt blocks in `input()`. Ctrl+C during an AI wait is a KeyboardInterrupt that abandons the lookup.
- While a command runs, the user's terminal is switched to pass keys through unechoed and uncooked (ISIG kept) and one helper thread, blocked in `select()`, copies them to the command's PTY. The PTY's own line discipline then does the echo and editing, so a password prompt hides input with no extra code, and Ctrl+D reaches the command as end-of-input. Ctrl+C stays a signal to us: the handler only writes to a pipe and the helper thread calls the controller's stop (the handler must not take the runner's lock).
- Hand-off: full-screen programs and root shells run as a plain foreground child on the user's terminal (SIGINT ignored by us meanwhile, terminal mode restored after) instead of opening xfce4-terminal. Not a terminal on stdin → refused with a message.
- No display: URL and web-search intents print the URL, file/folder intents print the path with a suggested command, app launches are refused. With a display set the desktop openers are used as in the GUI. Clipboard: the desktop tools when a display is set, else an OSC 52 escape (payload capped at 74 kB) with a note that some terminals ignore it; `--about --copy` does the same.
- Not done on purpose: watching the shell's history file for changes (the GUI uses inotify through Qt); the CLI reads it once at start, since anything else would need a thread or polling.

## 2026-11-11 The panel, Settings dialog and status bar are plain commands in the CLI
- Decision: `cli_commands.py` adds `fav` (list/add/run/rm/mv/rename), `!N`, `config` (show/get/set/edit) and `status` to the CLI only. They print lines; there is no picker or full-screen list. `fav run` and `!N` only put the command on the prompt line (readline pre-input), so anything they recall still goes through the router and `security.validate` when the user presses Enter. `!N` itself is not added to history. `fav rm` asks y/N.
- `config set` goes through `config.save_user_settings`, the same function the Settings dialog saves with: the merged result is validated first and nothing is written on an error. Any key in the config model can be set; `config` (no arguments) lists `config.SETTINGS_KEYS`, the keys the dialog edits (a test keeps the two equal). Values are parsed as YAML scalars or flow lists. `config edit` backs the file up in memory, runs `$VISUAL`/`$EDITOR` (else nano, vi) on the terminal, reloads, and restores the old file if the edit doesn't validate.
- `status` is the status bar on demand: no cloud ping, Ollama probed only when enabled and only then. It re-reads whether a Jev key is present, so adding or removing one shows without a restart.
- The CLI has its own help text (`Controller.help_text`), so `help` there lists only what works there. `settings`, `panel`, `favourites`, `theme` typed alone answer "GUI only" with the CLI equivalent; with arguments they are ordinary requests.
- Favourites are re-read from the file before each `fav` command, so changes made by the window are seen. The window still reads the file once at start: a window left open while favourites are changed over SSH shows them after a restart, and saving from that window would overwrite them. Live sync would need a file watcher in both; left out to keep the CLI free of threads and polling.

## Deferred (headless CLI)
- Full-screen TUI with side panels, fuzzy pickers (fzf), text-mode browsing (w3m/lynx), a live status line, syntax-highlighted input, mouse support: each adds RAM/CPU or a dependency.
- Re-reading the shell history file while the CLI is open (the GUI does, through Qt's inotify watcher).
- Live favourites sync between an open window and a CLI session.

## 2026-11-13 install.sh links ~/.local/bin/somaari-terminal to run.sh
- Decision: `install.sh` makes `~/.local/bin/somaari-terminal` a symlink to the checkout's `run.sh`; `uninstall.sh` removes it. It is written only when the path is free or already a symlink to a file named `run.sh` (ours, or a moved checkout's); anything else is left alone and reported. Uninstall removes it only when it points to this checkout's `run.sh`.
- Reason: the command existed only in `.venv/bin`, so `somaari-terminal --cli` over SSH failed unless the venv was activated. `~/.local/bin` is user-level (no sudo) and on PATH by default on Debian once it exists (`~/.profile`), so install.sh notes when it isn't on PATH yet. A symlink to `run.sh` rather than to `.venv/bin/somaari-terminal` keeps one launch path (venv activation, `.env` handling) for the menu, the command and SSH.

## 2026-11-27 somaari-common moved to common/python in somaari-site
- Decision: `pyproject.toml` installs `somaari-common @ git+https://github.com/ashwinkrpi/somaari-site#subdirectory=common/python` (replacing the standalone `ashwinkrpi/somaari-common` repository).
- Reason: `somaari-common`, `somaari-site` and `somaari-docs` were merged into `somaari-site`; the distribution name (`somaari-common`) and Python module (`somaari_about`) are unchanged.

## 2026-12-01 Child PTY sessions restore SIGHUP to SIG_DFL
- Decision: `_prepare_child()` in `executor.py` resets `SIGHUP` to `SIG_DFL` before `TIOCSCTTY`.
- Reason: Python's `subprocess.Popen(..., restore_signals=True)` only restores `SIGPIPE`/`SIGXFSZ`/`SIGXFZ`, leaving `SIGHUP` ignored when the app itself is started under `nohup` or a signal-ignoring session; without resetting it, leftover background jobs ignore the cleanup `SIGHUP` on shell exit.
