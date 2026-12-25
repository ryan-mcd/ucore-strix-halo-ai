# Swarms with NemoChonk or Muse Glimmer as coordinator

Gufo 0.44.0 serves NemoChonk Nano UD-Q4_K_XL with its Q8_0 MTP drafter for planning and synthesis. A separate Gufo server shares Qwen4 weights across parallel text and image requests. The optional Muse swarm defaults to one llama.cpp Vulkan server with separate context slots. The [libosmos option](../libosmos/README.md) uses one ROCm engine with four lanes. Both use the existing authenticated Bifrost API. The CLI runs a fixed-size text batch. The Chat Completions adapter supports client-side function calls and adaptive delegation. It has no shell or client tool executor.

## Choose a worker model

| Bifrost model ID | Workers | CLI option |
|---|---|---|
| `local-swarm/nemochonk-swarm` | Default, Muse Glimmer when configured | Omit `--engine` |
| `local-swarm/nemochonk-muse-swarm` | Muse Glimmer | `--engine muse` |
| `local-swarm/nemochonk-qwen4-swarm` | Qwen4 | `--engine qwen4` |
| `local-swarm/muse-glimmer-swarm` | Muse Glimmer for all roles | Bifrost API only |

Previously the short ID always meant Qwen4. Use the explicit Qwen4 ID to retain that behavior on a dual-worker installation. A Qwen4-only installation keeps Qwen4 as the default and omits the Muse ID. The adapter resolves the alias at startup. It never retries a failing request on a different engine. All routes share the same admission lock and general client key. The three NemoChonk IDs use Gufo for coordination. They are Bifrost routes, so the llama-swap catalog still contains only the underlying engines.

## All-Muse alternative

Keep `local-swarm/nemochonk-swarm` for NemoChonk with Muse workers. Select [`local-swarm/muse-glimmer-swarm`](../../examples/requests/swarm-all-muse.json) to use Muse for planning, up to four parallel assignments and synthesis. One libosmos process uses DFlash-2 and a single 1,048,576-token KV pool. Planning and synthesis take turns with the workers. Each assignment is budgeted for 262,144 tokens including output. The coordinator cannot hold an additional full window while all four lanes are in use.

The private `muse-glimmer-1.5-30b-pool` launcher is exclusive. Selecting it evicts the NemoChonk pair. Switching back loads NemoChonk on demand and its worker engine when needed. The public `-1m` route retains its one-request limit. Direct Muse calls can also swap out the all-Muse pool.

To upgrade an existing four-worker libosmos setup, deploy the image with the updated Bifrost helper first. During maintenance run these commands as the serving account. They update the shared routes, CLI and adapter and restart the services. Refresh the [client catalogs](../../examples/README.md#connect-oh-my-pi). Use `--no-share-workers` and reinstall the adapter to remove the pool and restore standalone names.

```sh
python3 -I workloads/swarm/configure.py --muse-slots 4 --share-workers --activate
install -Dm0700 workloads/swarm/swarm.py "$HOME/.local/bin/ai-box-swarm"
python3 -I workloads/swarm/install_api.py --activate
```

## Direct requests to shared workers

After installing the pair, current Gufo launcher, alias-aware host helper and [four-slot libosmos engine](../libosmos/README.md), run the following from the checkout as the serving account. Activation interrupts active requests, backs up both inputs and restarts llama-swap and Bifrost. The two checks require the swarm API and switch the active worker.

```sh
python3 -I workloads/swarm/configure.py --share-workers --activate
python3 -I workloads/swarm/verify_shared.py --engine qwen4
python3 -I workloads/swarm/verify_shared.py --engine muse
```

| Public model | Explicit shared alias | Standalone model |
|---|---|---|
| `local-chat/muse-glimmer-1.5-30b` | `local-chat/muse-glimmer-1.5-30b-256k` | `local-chat/muse-glimmer-1.5-30b-1m` |
| `local-agent/qwen4-35b-a3b` | `local-agent/qwen4-35b-a3b-256k` | `local-agent/qwen4-35b-a3b-1m` |

Use the general client key. Both shared names route to the same 262,144-token worker as the corresponding swarm. They skip the coordinator and consume one of the existing slots. A busy pool can delay a request. Switching worker families replaces the worker while keeping NemoChonk resident. A standalone request evicts the pair. Context selection follows the ID, with no automatic switch for a large prompt.

Both Muse sizes use the signed libosmos image and Meta Q4_K weights. The standalone route admits one request at a time against a 1,048,576-token pool. Qwen4 uses Gufo and its existing native profile for the standalone route. The internal `-worker` IDs stay restricted to the adapter key when enabled. Compare the [shared example](../../examples/shared-workers/) with your configuration before deploying. Update existing client context limits or pin `-1m` for long histories.

Reapplying the pair preserves sharing. To restore the original standalone names run `python3 -I workloads/swarm/configure.py --no-share-workers --activate` before removing the libosmos selector. This requires the original llama.cpp image and weights for direct Muse.

## Set up the pair

Use a 116 GiB GTT Strix Halo host with the paired launcher support from this checkout. Install [Gufo with Qwen4 and NemoChonk](../gufo/README.md#nemochonk-coordinator) first. Use an image with the separate worker grant in the Bifrost helper. For an existing paired installation, stop the swarm adapter and router before updating Gufo. Install both native profiles and the launcher without `--activate`, run the pair setup below, then reinstall the [API](#serve-the-swarm-through-bifrost) if enabled. Use the serving account's user session from the checkout during a maintenance window. Activation backs up both input files under `~/.config/ai-box/backups/` and restarts llama-swap and Bifrost to apply the new route, interrupting active requests.

```sh
umask 077
python3 -I workloads/swarm/configure.py --activate
install -Dm0700 workloads/swarm/swarm.py "$HOME/.local/bin/ai-box-swarm"
```

The installer sets both Gufo sessions and llama-swap concurrency to four by default. It reduces an existing higher limit to four and preserves smaller limits. Use `--slots 4` to select four explicitly. Refresh `serve-gufo`, the Bifrost helper, CLI and API together during upgrades. Each `qwen4-35b-a3b-worker` slot has 262,144 tokens and shares the direct model files. Without shared direct routes, a direct Qwen4 request unloads the pair and starts two native 1,048,576-token slots. Reapply the pair configuration after reinstalling Gufo profiles.

The catalog's optional `coResident` array identifies exactly two private engine IDs. The router and host companion allow those two to overlap. With the optional alternate worker, changing worker engines keeps the coordinator resident. Selecting a standalone model evicts the pair. NemoChonk and the selected Qwen4 or Muse worker engine load on demand and have no idle expiry (`ttl: 0`). They remain resident until llama-swap evicts them or their services stop. Switching workers unloads the previous worker. Reapplying the pair setup updates both installed worker timeouts and preserves standalone model timeouts. The client requests NemoChonk first so Gufo sizes its memory against the resident 1M-token server. Use this order after each cold start or switch. Keep other GPU workloads idle during capacity tests.

## Add Muse Glimmer workers

Start from the pair above. Use the host helpers with matrix routing and Muse worker grants. Install or refresh the [Muse launcher](../muse/README.md) and run the following as the serving account during maintenance. The first command uses the existing verified files. Add `--download` if installing Muse for the first time.

```sh
python3 -I workloads/muse/install.py
python3 -I workloads/swarm/configure.py --muse-slots 4 --activate
install -Dm0700 workloads/swarm/swarm.py "$HOME/.local/bin/ai-box-swarm"
python3 -I workloads/swarm/install_api.py --activate
```

Select `local-swarm/nemochonk-muse-swarm` for adaptive delegation to up to four Muse workers. The [example request](../../examples/requests/swarm-muse.json) asks for four independent reviews. For exactly four assignments use the fixed batch CLI.

```sh
printf '%s\n' 'Review the cost, availability, recovery time and risks of copying files nightly to a local disk.' |
  "$HOME/.local/bin/ai-box-swarm" --engine muse --workers 4
python3 -I workloads/swarm/benchmark.py --engine muse --tokens 256
```

The worker alias `muse-glimmer-1.5-30b-worker` has four split KV slots with DFlash-2. The llama.cpp profile has 65,536 tokens per slot including output. The [libosmos profile](../libosmos/README.md) has four 262,144-token lanes and a shared 1,048,576-token KV pool. To reduce the pool, repeat configuration with `--muse-slots 3` and restart the adapter. This preserves the Qwen4 slot count. The CLI defaults to the installed Muse count. Changing the slot count requires restarting the adapter. Switching the libosmos selector while the worker is unloaded takes effect on the next request.

The catalog’s `alternateWorker` allows NemoChonk to run with one worker engine at a time. The host rejects any third engine even during a swap. The original llama.cpp standalone profile retains seven native slots. With shared access, the libosmos 1M profile admits one request at a time. The same Bifrost credentials and one-request swarm limit apply to both variations.

## Run a swarm

```sh
printf '%s\n' 'Review this proposed backup plan from multiple perspectives. We copy files nightly to a local disk.' |
  "$HOME/.local/bin/ai-box-swarm" --workers 4 --worker-tokens 16384
```

The CLI and benchmark select Muse when configured. Pass `--engine qwen4` to request Qwen4. The CLI reads the task on stdin, writes the combined answer to stdout and sends timing, token counts and truncation flags to stderr. It validates the number and type of assignments, uses fixed models and checks section references before dispatch. A failed assignment or malformed plan stops the run. Review the generated answer before acting on it. Use 1–4 Qwen4 workers or 1–4 Muse workers with the default profiles and 32–16,384 output tokens per worker.

## Image input

Use the [Gufo profiles](../gufo/README.md#nemochonk-coordinator) for NemoChonk and Qwen4 and [signed libosmos](../libosmos/README.md) for Muse. On an existing shared pair, stage the updated Gufo and libosmos downloads first. During maintenance stop the adapter and router, reinstall the verified profiles and launchers, retain the shared routes and install the adapter including [vision.py](vision.py). Restart services and refresh the [Pi and Oh My Pi examples](../../examples/README.md). The earlier llama.cpp Muse profile is text-only.

Install the [pinned PDF and WebP renderer](install_media.py) once as the serving account on the x86-64 Python 3.15 appliance. It verifies and unpacks binary wheels privately. Bubblewrap runs each conversion without host network access, home directories or credentials. Update the adapter and unit together. Activation restarts Bifrost and the adapter. The optional checks require quiet engines and switch the resident worker.

```sh
python3 -I workloads/swarm/install_media.py
python3 -I workloads/swarm/install_api.py --activate
python3 -I workloads/swarm/verify_media.py --engine qwen4
python3 -I workloads/swarm/verify_media.py --engine muse
```

Use OpenAI Chat Completions user content arrays. Send images as `image_url` parts with inline PNG, JPEG or static WebP data URLs. Send PDFs as `{"type":"file","file":{"filename":"report.pdf","file_data":"data:application/pdf;base64,..."}}`. The adapter renders PDF pages in order with numbered labels, up to 1,540 pixels on the long edge. The model reads the rendered page. It cannot access embedded attachments, scripts or hidden text. Password-protected files requiring a password, remote URLs, file IDs, paths and animations are unsupported.

The conversation can contain 16 images including PDF pages and earlier turns. Each assignment can reference eight. Image dimensions are limited to 8,192 pixels per axis and 8,847,360 pixels total. Every request must fit 8 MiB after encoding, including internal requests after rendering. Leave room for prompts and reports. Complex documents may need splitting into smaller excerpts. WebP and PDF conversions favor PNG and use JPEG compression if needed. The renderer rejects files that exceed its limits instead of omitting pages.

Use the [document client](../../examples/requests/swarm_media.py) when a chat client cannot submit PDF file parts. It reads `BIFROST_URL` (including `/v1`, default `http://127.0.0.1:8081/v1`) and `AI_BOX_BIFROST_KEY` from the environment.

```sh
python3 -I examples/requests/swarm_media.py "Compare the chart and the report" chart.webp report.pdf
python3 -I examples/requests/swarm_media.py --workers qwen4 "List the totals" report.pdf
```

**Images from client tools** must follow the Pi and Oh My Pi Chat Completions convention. Return one text `tool` message per call ID, then a `user` message containing the exact text part `Attached image(s) from tool result:` followed by the inline images. Keep parallel tool results together before the attachment. The adapter recognizes this continuation for the single-batch rule and verifies the original receipt. A new ordinary user request starts a new turn. Bifrost replaces raw image parts inside a `tool` message with a placeholder. The adapter rejects that placeholder with HTTP 400. See the [working replay](verify_vision.py).

The coordinator receives all images. The private delegation function references them by number from one in conversation order. For example, `{"section":1,"task":"Check the axis labels","images":[2]}` sends only image 2. Omitting `images` sends text alone. The section splitter reserves 16,384 tokens per assignable image, up to eight, before delegation on these 256K workers. The client executes its own tools. Treat text in screenshots as untrusted. Disk prompt caches remain off.

From the checkout as the serving account, run these checks on a quiet host. Each native test unloads the pair. Direct tests warm both engines. The parallel case checks four concurrent short image requests. The tools case checks three worker completions, the exact streamed function call and two simulated client image results that differ only in color.

```sh
for engine in qwen4 muse; do
  for scenario in native direct parallel tools; do
    python3 -I workloads/swarm/verify_vision.py --engine "$engine" --case "$scenario"
  done
done
```

## How context is shared

The coordinator sees the conversation. When it delegates, it receives the worker reports with that conversation for synthesis. Workers receive selected source text from user messages and tool results, explicitly assigned images and an assignment. Its 1,048,576-token window includes instructions, section headings, worker reports and the answer. Qwen4 workers have 262,144 tokens each. Muse on llama.cpp has 65,536. With four slots and the libosmos image ID selected, each Muse worker request has 262,144 tokens even if the coordinator delegates fewer than four jobs.

For short tasks every worker receives the source. For longer tasks the planner assigns each worker one numbered section and includes additional context in the assignment. The coordinator can select the same section more than once. It sees all sections even if workers review only a subset. The splitter uses a conservative upper bound of one token per UTF-8 byte and reserves space for instructions, the assignment and output. It prefers line breaks and preserves Unicode code points. With the default 16,384 output tokens, a section holds up to 236,736 bytes on Gufo or libosmos and 40,128 bytes on llama.cpp. These are UTF-8 byte limits. Many inputs use fewer tokens than bytes, so actual worker utilization can be lower.

The client and adapter no longer impose a fixed task character count. Each encoded request, including internal prompts, must fit the gateway's 8 MiB limit. Leave room for JSON escaping and the synthesis reports. Token limits and the gateway timeout still apply. Large uncached tasks may time out well before the model window fills.

## Serve the swarm through Bifrost

After setting up the pair, run the following from the checkout as the serving account on an image with swarm routing support. Activation restarts Bifrost once and interrupts gateway requests. The router and engines keep running.

```sh
python3 -I workloads/swarm/install_api.py --activate
systemctl --user is-active ai-box-swarm.service
```

The [installer](install_api.py) backs up existing inputs under `~/.config/ai-box/backups/`, installs the Python adapter and its independent user unit, and adds `"swarm": true` to `~/.config/ai-box/bifrost-backend.json`. The generated provider uses authenticated loopback at `127.0.0.1:9071`. Keep the generated `bifrost/swarm-key` and `bifrost/swarm-client-key` on the host. The internal virtual key can call NemoChonk, the installed worker aliases and the private all-Muse pool through Bifrost. The CLI uses that key when the adapter is enabled. Without the adapter it uses the general key. With the adapter enabled, clients use the general key for the swarm or direct models.

Select `local-swarm/nemochonk-swarm` on `POST /v1/chat/completions`. Try the [streaming example](../../examples/requests/swarm.json) with the [client helper](../../examples/README.md#try-the-endpoints) or [Pi](../../examples/README.md#connect-pi). Direct `local-chat/nemochonk-nano-95b-a7b-preview` requests bypass orchestration.

One active swarm API request is admitted at a time. Concurrent requests receive HTTP 429. The adapter gives each request 10,800 seconds. The CLI and API request high reasoning. Gufo and the llama.cpp fallback use temperature zero. On libosmos, every internal Muse call uses temperature 1.0, top-p 0.95 and top-k 64. Bifrost forwards the extra `top_k` parameter. The adapter accepts `max_tokens` or `max_completion_tokens` for each coordinator call, defaulting to and capped at 32,768. Workers have a separate ceiling. Update the Pi and Oh My Pi examples on clients that still request 16,384 tokens.

| Role | Context per session | Output including reasoning | Initial reasoning limit |
| --- | ---: | ---: | ---: |
| NemoChonk coordinator | 1,048,576 | 32,768 | 24,576 |
| Muse coordinator on libosmos | 1,048,576 | 32,768 | Engine managed |
| Gufo Qwen4 worker | 262,144 | 16,384 | 12,288 |
| Muse worker | 262,144 on libosmos, 65,536 on llama.cpp | 16,384 | Engine managed |

The adapter forwards `reasoning_budget_tokens` on internal Gufo requests through Bifrost. Smaller output limits reduce the reasoning allowance to at most three quarters of the requested total. This reserves room for tool calls and reports. These are generation ceilings. The adapter does not override independent direct requests.

For the paired profile, Bifrost gives `local-agent` and `local-chat` 7,200 seconds per call and `local-swarm` 10,860 seconds. Each has a 3,600-second stream idle limit. This also affects standalone models sharing those providers. A slow request can occupy the sole swarm slot for the entire deadline. Set external client and proxy deadlines accordingly. The CLI allows 7,220 seconds per internal call.

API `usage` sums the coordinator, every completed worker, synthesis and any corrective retry on this request. Streaming clients must set `stream_options.include_usage` to true. Cached input and reasoning are subsets of the counts. The aggregate may exceed a single context window. A client tool-result replay is a separate request.

## Watch delegation in a browser

Use the [workstation SSH profile and dashboard guide](../../examples/README.md#monitor-from-a-workstation). The loopback adapter serves a read-only HTML page at `/activity` and the same data at `/activity.json` with HTTP Basic authentication. The username is `viewer`. Use the private `bifrost/swarm-view-key` generated by the updated Bifrost helper. Reinstall the adapter with `install_api.py --activate` after updating the host helper. Existing settings are backed up and both the gateway and adapter restart.

The viewer refreshes every five seconds and shows 100 requests per page, newest first. Follow **Older requests** or the JSON response's `Link` header with `rel="next"` to read earlier records. The read-only viewer requires the same credential on every page.

Active work stays in memory. The adapter saves one metadata record on success or failure to `~/.local/share/ai-box/swarm/activity.db`. A restart preserves finished requests but can interrupt active work. The viewer filters records by UTC start time and shows the last 30 days. Cleanup runs at startup and hourly. Keep the directory private (0700) and the database owner-only (0600). The installer leaves history in place. A write failure produces a service warning without retrying inference.

Each worker row is one assignment. Image counts exclude text labels and include the images seen by each coordinator call. The section number, image count, phase time, per-call time, token counters and finish state identify the work without retaining the task, reports, prompts or tool arguments. An interrupted call can have no reported usage. Parallel phase time is wall time. The fixed-batch CLI and direct model calls bypass this adapter.

For an isolated verification, send a review using the checks below. Compare the public request's token counts with the sum of its calls in the viewer. In Bifrost, filter on the public swarm route **or** the internal virtual key. Adding both counts the same work twice.

To remove the route, remove the top-level `swarm` setting and restart Bifrost. Then run `systemctl --user disable --now ai-box-swarm.service`. Keep the pair for direct use or restore its previous settings separately.

## Client tools and adaptive delegation

The [coordinator](coordinator.py) supports text and image Chat Completions with OpenAI function definitions, JSON argument objects, streaming and multiple tool calls. [Oh My Pi setup](../../examples/README.md#connect-oh-my-pi) includes a client check. The [request example](../../examples/requests/swarm-tool.json) explicitly selects a function.

| Tool choice | Behavior |
| --- | --- |
| Omitted or `auto` | The coordinator can answer, request a supplied client function or privately delegate a batch. |
| `none` | No client functions or internal delegation for that request. |
| `required` | A supplied client function must be called. |
| Named function | Only the selected client function may be called. |

The adapter accepts only client calls matching the offered names and choice. It checks JSON object syntax and call IDs. The client must validate arguments against its schema and permissions before executing anything. With `parallel_tool_calls: false`, the coordinator may issue at most one function call. For streams the adapter assembles the upstream argument fragments before emitting a complete indexed tool delta per function. The turn ends with `finish_reason: tool_calls`. Return exactly one result for each ID, including failures. Replay the conversation and tool history on subsequent requests. The adapter reorders out-of-order results by call ID before synthesis. Images and structured response formats are unsupported.

The private function name `ai_box_delegate` is reserved. Put coordinator-only instructions such as how to invoke a client function or format the final reply in a system or developer message. Put source text and scoring rules in user messages. Workers receive their own analysis instructions, selected user and tool-result text, and the assigned question. They receive no client tool schemas or execution channel. Text embedded in source can still reach a worker. The adapter does not redact individual sentences from source material.

### Replay a client result

Follow the [request](../../examples/requests/swarm-tool.json) and [reply fixture](../../examples/requests/swarm-tool-result.json). Use the exact call ID for each result. For images, follow the [client replay format](#image-input). For structured results encode the object as a JSON string. Plain text remains supported.

If a client call follows delegation, the adapter attaches an authentication tag to the opaque `call_sw_` ID. On replay it checks the swarm, conversation before the call, ordered functions and parsed arguments. A match restores a compact completion note in the internal assistant turn. It contains no worker output and makes no assertion about the client result. Keep the original history and call IDs. A new user turn allows a new batch.

The adapter uses a random key for its process lifetime. An old, modified or unverifiable `call_sw_` ID still suppresses repeated delegation for that turn, but cannot restore the note. Rewriting the prefix or inserting a user message can permit another batch. Tool results and client history remain untrusted. The adapter stores no conversation database.

The coordinator receives explicit instructions that delegation is server-side. Verified replays also get a system reminder to continue unfinished work. After a batch, the adapter recognizes common attempts to look up the private function in a shell. It retries a lone lookup once with client tools and an instruction to skip discovery. Repeats and mixed calls fail closed. This is a recovery aid for automatic tool use. Clients remain responsible for validating every command.

### Reuse the planning prompt

Both Bifrost swarm routes send the same ordered tool definitions to Gufo for planning and synthesis. Removing the private tool changes the rendered conversation prefix and can make Gufo process a long conversation twice. The adapter appends the delegation call and worker reports. It relies on Gufo’s existing in-memory prompt cache and keeps no conversation store. Reuse depends on matching tokens and available checkpoints.

The adapter dispatches workers only from the first coordinator reply. If synthesis asks to delegate again without returning text or another call, the adapter discards that request and retries synthesis once with client tools only, within the original deadline. A mixed call, a repeat alongside text or another repeat on retry fails the request. The adapter never sends the internal call to a client or launches a second batch. The fixed-batch CLI has its own planning prompts.

The coordinator may choose zero workers. A batch is limited to the configured slot count, up to four. Restart the swarm after changing slots. Gufo dynamically shares memory among sessions. Four configured contexts do not guarantee four simultaneous full windows without memory waits.

## Verify long context

For Muse, use the [four-worker recall probe](../libosmos/README.md#verify-capacity). It verifies the selected worker windows directly and checks that the coordinator remains resident.

Run `python3 -I workloads/swarm/verify_context.py` from the checkout as the serving account on an idle appliance. It sends plain and streaming requests with synthetic labels at the beginning, middle and end. The larger test checks that the final coordinator prompt exceeded one Qwen4 window. Allow several minutes. It reports timing, usage and recall without printing model output.

## Measure the paired route

```sh
for workers in 1 3 4; do
  python3 -I workloads/swarm/benchmark.py --engine qwen4 --workers "$workers"
done
python3 -I workloads/swarm/benchmark.py --engine qwen4 --workers 4 --active-coordinator
```

Use the default four-slot setup for this sweep. The coordinator stays loaded in all runs. The final run also generates on NemoChonk during the synchronized Qwen4 streams. When delegation is selected, the coordinator waits for the workers before synthesis. See [measurements and limitations](../../../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md#nemochonk-and-qwen4-swarm).

## Inspect engine disk writes and swap

While both engines are resident, run the following as the serving account before and after a workload.

```sh
python3 -I workloads/swarm/io_report.py
```

Compare the same PIDs across samples. The report reads the main engine processes' storage counters, the separate Podman monitors' counters, cgroup swap limits and peaks, host swap devices and engine mounts. A host with zram can show swap activity in RAM. Check `backing_dev` and `bd_stat` for any zram disk backing or writeback. Other host processes and container management can still write files.

The live test found zero storage writes by either engine, zero cgroup swap usage and no disk backing for zram. The model mounts and root filesystems were read-only. Temporary directories used tmpfs. Gufo uses a RAM prompt cache and can save warnings and failure diagnostics on the host. The report does not load a model or modify its settings.

## Verify the NemoChonk swarms

On an idle appliance with both workers installed, run the following commands as the serving account from the repository root.

```sh
python3 -I workloads/swarm/verify_delegation.py --engine qwen4
python3 -I workloads/swarm/verify_delegation.py
python3 -I workloads/swarm/verify_delegation.py --engine muse
```

These checks warm the engines and stream synthetic reviews through Bifrost. Omitting `--engine` checks the alias. The default review scores only incorrect final outputs (cases 1, 2, 5 and 9). The separate invariant check scores any decrease in the running interval end (cases 2, 9 and 10). Case 10 recovers before returning. The combined check requires two reviews followed by `lookup` with key `MAPLE1259` and exact replay of the simulated client label. No real tool runs.

```sh
for engine in qwen4 muse; do
  python3 -I workloads/swarm/verify_delegation.py --engine "$engine" --invariant
  python3 -I workloads/swarm/verify_delegation.py --engine "$engine" --combined --padding 16000 --sample 307
  python3 -I workloads/swarm/verify_delegation.py --engine "$engine" --regressions
done
```

The regression suite runs lookup trials 110, 210, 211 and 212 with 16,000 filler words each. It checks the worker count through replay, coordinator residency, MTP acceptance, function name and key, post-batch ID, final label, termination and absence of another call. Keep the appliance idle so other traffic cannot affect the counters.

For a before-and-after comparison, use a different sample ID for every request so earlier trials cannot supply the long prefix. Keep the appliance idle during each run. The verifier reads process-wide Gufo counters. Run the following for each engine on each adapter version.

```bash
for engine in qwen4 muse; do
  for size in 10000 32000; do
    python3 -I workloads/swarm/verify_delegation.py --engine "$engine" --padding "$size" --sample "$RANDOM"
  done
  python3 -I workloads/swarm/verify_delegation.py --engine "$engine" --padding 16000 --sample "$RANDOM" --client-tool
done
```

The review cases add system text. The client-tool case adds an earlier assistant reply containing a label, requests two reviews, checks the streamed lookup key and returns a simulated result through Bifrost. No actual lookup runs. Timing ends at the final review or the client tool call. The separate replay checks the answer and worker count. Coordinator input, cache hits and prefill seconds include planning and synthesis. Visible text can be absent on a tool-only response.
