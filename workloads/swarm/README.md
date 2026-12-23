# NemoChonk coordinator with Qwen4 or Muse Glimmer workers

Gufo 0.44.0 serves NemoChonk Nano UD-Q4_K_XL with its Q8_0 MTP drafter for planning and synthesis. A separate Gufo server shares Qwen4 weights across parallel text requests. The optional Muse swarm defaults to one llama.cpp Vulkan server with separate context slots. The [libosmos option](../libosmos/README.md) uses one ROCm engine with four lanes. Both use the existing authenticated Bifrost API. The CLI runs a fixed-size text batch. The Chat Completions adapter supports client-side function calls and adaptive delegation. It has no shell or client tool executor.

## Set up the pair

Use a 116 GiB GTT Strix Halo host with the paired launcher support from this checkout. Install [Gufo with Qwen4 and NemoChonk](../gufo/README.md#nemochonk-coordinator) first. Use an image with the separate worker grant in the Bifrost helper. For an existing paired installation, stop the swarm adapter and router before updating Gufo. Install both native profiles and the launcher without `--activate`, run the pair setup below, then reinstall the [API](#serve-the-swarm-through-bifrost) if enabled. Use the serving account's user session from the checkout during a maintenance window. Activation backs up both input files under `~/.config/ai-box/backups/` and restarts llama-swap and Bifrost to apply the new route, interrupting active requests.

```sh
umask 077
python3 -I workloads/swarm/configure.py --activate
install -Dm0700 workloads/swarm/swarm.py "$HOME/.local/bin/ai-box-swarm"
```

The installer sets the worker’s Gufo slots and router concurrency limit together. The default is ten. It migrates the previous pair to `qwen4-35b-a3b-worker`, which uses the same files as the direct Qwen4 route. The worker has 65,536 tokens per slot. A direct Qwen4 request unloads the pair and starts two native 1,048,576-token slots. In the earlier Strata test, six 65,472-token prompts completed without Gufo memory waits. A seventh triggered one wait. Use `--workers 6` or fewer for tasks near the context limit. The worker count on the client controls only the size of the current batch. Keep it within the installed slot count. Reapply the pair configuration after reinstalling Gufo profiles.

The catalog's optional `coResident` array identifies exactly two private engine IDs. The router and host companion allow those two to overlap. With the optional alternate worker, changing worker engines keeps the coordinator resident. Selecting a standalone model evicts the pair. NemoChonk starts on its first request and has no idle expiry. Qwen4 retains its normal idle timeout. The client requests NemoChonk first so Gufo sizes its memory against the resident 1M-token server. Use this order after each cold start or switch. Keep other GPU workloads idle during capacity tests.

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

The catalog’s `alternateWorker` allows NemoChonk to run with one worker engine at a time. The host rejects any third engine even during a swap. Standalone Muse retains seven native slots. The same Bifrost credentials and one-request swarm limit apply to both variations.

## Run a swarm

```sh
printf '%s\n' 'Review this proposed backup plan from multiple perspectives. We copy files nightly to a local disk.' |
  "$HOME/.local/bin/ai-box-swarm" --workers 4 --worker-tokens 8192
```

The CLI reads the task on stdin, writes the combined answer to stdout and sends timing, token counts and truncation flags to stderr. It validates the number and type of assignments, uses fixed models and checks section references before dispatch. A failed assignment or malformed plan stops the run. Review the generated answer before acting on it. Use 1–10 Qwen4 workers or 1–4 Muse workers with the default profiles and 32–8,192 output tokens per worker.

## How context is shared

NemoChonk sees the conversation. When it delegates, it receives the worker reports with that conversation for synthesis. Workers receive only selected source text from user messages and tool results plus an assignment. Its 1,048,576-token window includes instructions, section headings, worker reports and the answer. Each worker has a 65,536-token window on Qwen4 or llama.cpp. With four slots and the libosmos image ID selected, each Muse request has 262,144 tokens even if the coordinator delegates fewer than four jobs.

For short tasks every worker receives the source. For longer tasks the planner assigns each worker one numbered section and includes additional context in the assignment. The coordinator can select the same section more than once. It sees all sections even if workers review only a subset. The splitter uses a conservative upper bound of one token per UTF-8 byte and reserves space for instructions, the assignment and output. It prefers line breaks and preserves Unicode code points. With the default 8,192 output tokens, each section holds up to 244,928 bytes on libosmos or 48,320 bytes on the other profiles. These are UTF-8 byte limits. Many inputs use fewer tokens than bytes, so actual worker utilization can be lower.

The client and adapter no longer impose a fixed task character count. Each encoded request, including internal prompts, must fit the gateway's 8 MiB limit. Leave room for JSON escaping and the synthesis reports. Token limits and the gateway timeout still apply. Large uncached tasks may time out well before the model window fills.

## Serve the swarm through Bifrost

After setting up the pair, run the following from the checkout as the serving account on an image with swarm routing support. Activation restarts Bifrost once and interrupts gateway requests. The router and engines keep running.

```sh
python3 -I workloads/swarm/install_api.py --activate
systemctl --user is-active ai-box-swarm.service
```

The [installer](install_api.py) backs up existing inputs under `~/.config/ai-box/backups/`, installs the Python adapter and its independent user unit, and adds `"swarm": true` to `~/.config/ai-box/bifrost-backend.json`. The generated provider uses authenticated loopback at `127.0.0.1:9071`. Keep the generated `bifrost/swarm-key` and `bifrost/swarm-client-key` on the host. The internal virtual key can call NemoChonk and the installed worker aliases through Bifrost. The CLI uses that key when the adapter is enabled. Without the adapter it uses the general key. With the adapter enabled, clients use the general key for the swarm or direct models.

Select `local-swarm/nemochonk-swarm` on `POST /v1/chat/completions`. Try the [streaming example](../../examples/requests/swarm.json) with the [client helper](../../examples/README.md#try-the-endpoints) or [Pi](../../examples/README.md#connect-pi). Direct `local-chat/nemochonk-nano-95b-a7b-preview` requests bypass orchestration.

One active swarm API request is admitted at a time. Concurrent requests receive HTTP 429. The CLI and API request high reasoning effort with temperature zero and allow up to 16,384 tokens for planning and 8,192 per worker. Reasoning consumes output budget. The final answer accepts `max_tokens` or `max_completion_tokens`, defaulting to and capped at 16,384. The adapter has a 10,800-second deadline for the four-lane libosmos profile and 580 seconds otherwise.

Bifrost sets deadlines per provider. With the Muse worker alias configured, all `local-chat` calls have 7,200 seconds, and `local-swarm` calls have 10,860 seconds if that provider is enabled. Both permit 3,600 seconds of silence between stream chunks. Other providers retain the 600-second default. A slow request can occupy the sole swarm slot for the entire deadline. Allow more than 10,860 seconds on external clients and proxies for long jobs. The fixed-batch CLI allows 7,220 seconds per libosmos-profile call, including the planner and synthesis.

API usage describes the last coordinator call. Independent worker costs are excluded.

To remove the route, remove the top-level `swarm` setting and restart Bifrost. Then run `systemctl --user disable --now ai-box-swarm.service`. Keep the pair for direct use or restore its previous settings separately.

## Client tools and adaptive delegation

The [coordinator](coordinator.py) supports text Chat Completions with OpenAI function definitions, JSON argument objects, streaming and multiple tool calls. [Oh My Pi setup](../../examples/README.md#connect-oh-my-pi) includes a client check. The [request example](../../examples/requests/swarm-tool.json) explicitly selects a function.

| Tool choice | Behavior |
| --- | --- |
| Omitted or `auto` | NemoChonk can answer, request a supplied client function or privately delegate a batch. |
| `none` | No client functions or internal delegation for that request. |
| `required` | A supplied client function must be called. |
| Named function | Only the selected client function may be called. |

The adapter accepts only client calls matching the offered names and choice. It checks JSON object syntax and call IDs. The client must validate arguments against its schema and permissions before executing anything. With `parallel_tool_calls: false`, the coordinator may issue at most one function call. For streams the adapter assembles the upstream argument fragments before emitting a complete indexed tool delta per function. The turn ends with `finish_reason: tool_calls`. Return exactly one result for each ID, including failures. Replay the conversation and tool history on subsequent requests. The adapter reorders out-of-order results by call ID before synthesis. Images and structured response formats are unsupported.

The private function name `ai_box_delegate` is reserved. Put coordinator-only instructions such as how to invoke a client function or format the final reply in a system or developer message. Put source text and scoring rules in user messages. Workers receive their own analysis instructions, selected user and tool-result text, and the assigned question. They receive no client tool schemas or execution channel. Text embedded in source can still reach a worker. The adapter does not redact individual sentences from source material.

### Replay a client result

Follow the [request](../../examples/requests/swarm-tool.json) and [reply fixture](../../examples/requests/swarm-tool-result.json). Return each tool result as text with the exact call ID. For structured results encode the object as a JSON string. Plain text remains supported.

If a client call follows delegation, the adapter attaches an authentication tag to the opaque `call_sw_` ID. On replay it checks the swarm, conversation before the call, ordered functions and parsed arguments. A match restores a compact completion note in the internal assistant turn. It contains no worker output and makes no assertion about the client result. Keep the original history and call IDs. A new user turn allows a new batch.

The adapter uses a random key for its process lifetime. An old, modified or unverifiable `call_sw_` ID still suppresses repeated delegation for that turn, but cannot restore the note. Rewriting the prefix or inserting a user message can permit another batch. Tool results and client history remain untrusted. The adapter stores no conversation database.

### Reuse the planning prompt

Both Bifrost swarm routes send the same ordered tool definitions to Gufo for planning and synthesis. Removing the private tool changes the rendered conversation prefix and can make Gufo process a long conversation twice. The adapter appends the delegation call and worker reports. It relies on Gufo’s existing in-memory prompt cache and keeps no conversation store. Reuse depends on matching tokens and available checkpoints.

The adapter dispatches workers only from the first coordinator reply. If synthesis asks to delegate again without returning text or another call, the adapter discards that request and retries synthesis once with client tools only, within the original deadline. A mixed call, a repeat alongside text or another repeat on retry fails the request. The adapter never sends the internal call to a client or launches a second batch. The fixed-batch CLI has its own planning prompts.

The coordinator may choose zero workers. For a batch, the service caps assignments at the installed slot count and ten short requests. A conservative estimate using the largest section and per-worker overhead reduces the Qwen4 ceiling to six at full context. Muse always stays within its installed three or four slots. The six-worker estimate comes from the earlier Strata pairing. Near-full capacity with the Gufo coordinator remains unmeasured. It does not reserve memory or account for independent GPU work. Restart the swarm after changing slots.

## Verify long context

For Muse, use the [four-worker recall probe](../libosmos/README.md#verify-capacity). It verifies the selected worker windows directly and checks that the coordinator remains resident.

Run `python3 -I workloads/swarm/verify_context.py` from the checkout as the serving account on an idle appliance. It sends plain and streaming requests with synthetic labels at the beginning, middle and end. The larger test checks that the final coordinator prompt exceeded one Qwen4 window. Allow several minutes. It reports timing, usage and recall without printing model output.

## Measure the paired route

```sh
for workers in 1 3 10; do
  python3 -I workloads/swarm/benchmark.py --workers "$workers"
done
python3 -I workloads/swarm/benchmark.py --workers 10 --active-coordinator
```

Use the default ten-slot setup for this sweep. The coordinator stays loaded in all runs. The final run also generates on NemoChonk during the synchronized Qwen4 streams. When delegation is selected, the coordinator waits for the workers before synthesis. See [measurements and limitations](../../../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md#nemochonk-and-qwen4-swarm).

## Inspect engine disk writes and swap

While both engines are resident, run the following as the serving account before and after a workload.

```sh
python3 -I workloads/swarm/io_report.py
```

Compare the same PIDs across samples. The report reads the main engine processes' storage counters, the separate Podman monitors' counters, cgroup swap limits and peaks, host swap devices and engine mounts. A host with zram can show swap activity in RAM. Check `backing_dev` and `bd_stat` for any zram disk backing or writeback. Other host processes and container management can still write files.

The live test found zero storage writes by either engine, zero cgroup swap usage and no disk backing for zram. The model mounts and root filesystems were read-only. Temporary directories used tmpfs. Gufo uses a RAM prompt cache and can save warnings and failure diagnostics on the host. The report does not load a model or modify its settings.

## Verify both swarms

On an idle appliance with both workers installed, run the following commands as the serving account from the repository root.

```sh
python3 -I workloads/swarm/verify_delegation.py --engine qwen4
python3 -I workloads/swarm/verify_delegation.py --engine muse
```

These checks warm the engines and stream synthetic reviews through Bifrost. The default review scores only incorrect final outputs (cases 1, 2, 5 and 9). The separate invariant check scores any decrease in the running interval end (cases 2, 9 and 10). Case 10 recovers before returning. The combined check requires two reviews followed by `lookup` with key `MAPLE1259` and exact replay of the simulated client label. No real tool runs.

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
