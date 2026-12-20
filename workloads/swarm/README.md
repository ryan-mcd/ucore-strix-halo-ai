# NemoChonk coordinator and Qwen4 workers

One Strata server plans and synthesizes. A single Gufo server shares Qwen4 weights across parallel text requests. Both use the existing authenticated Bifrost API. The CLI runs a fixed-size text batch. The Chat Completions adapter supports client-side function calls and adaptive delegation. It has no shell or client tool executor.

## Set up the pair

Use a 116 GiB GTT Strix Halo host with the paired launcher support from this checkout. Install [Gufo with Qwen4](../gufo/README.md) and [Strata](../strata/README.md) first. Update the installed Gufo launcher if it predates the `--max-connections` adjustment. Use the serving account's user session from the checkout during a maintenance window. Activation backs up both input files under `~/.config/ai-box/backups/` and restarts llama-swap, interrupting any active generation. Bifrost keeps running.

```sh
umask 077
python3 -I workloads/swarm/configure.py --activate
install -Dm0700 workloads/swarm/swarm.py "$HOME/.local/bin/ai-box-swarm"
```

The installer changes the installed Qwen4 slot count and the per-model router concurrency limit together. The default is ten. With the native 1M-token coordinator resident on the test host, six 65,472-token prompts completed without Gufo memory waits. A seventh triggered one wait. Use `--workers 6` or fewer for tasks near the context limit. The worker count on the client controls only the size of the current batch. Keep it within the installed slot count. Reapply the pair configuration after reinstalling Gufo profiles.

The catalog's optional `coResident` array identifies exactly two private engine IDs. The router and the host companion allow those two to overlap. Selecting another language model evicts both, freeing the GPU. NemoChonk starts on its first request and has no idle expiry. Qwen4 retains its normal idle timeout. The client requests NemoChonk first so Gufo sizes its memory against the resident 1M-token server. Use this order after each cold start or switch. Keep other GPU workloads idle during capacity tests.

## Run a swarm

```sh
printf '%s\n' 'Review this proposed backup plan from multiple perspectives. We copy files nightly to a local disk.' |
  "$HOME/.local/bin/ai-box-swarm" --workers 4 --worker-tokens 512
```

The CLI reads the task on stdin, writes the combined answer to stdout and sends timing, token counts and truncation flags to stderr. It validates the number and type of assignments, uses fixed models and checks section references before dispatch. A failed assignment or malformed plan stops the run. Review the generated answer before acting on it. Use 1–10 workers with the default profile and 32–2,048 output tokens per worker.

## How context is shared

NemoChonk sees the conversation. When it delegates, it receives the worker reports with that conversation for synthesis. Workers receive only selected source text from user messages and tool results plus an assignment. Its 1,048,576-token window includes instructions, section headings, worker reports and the answer. Each Qwen4 request has its own 65,536-token window.

For short tasks every worker receives the source. For longer tasks the planner assigns each worker one numbered section and includes additional context in the assignment. The coordinator can select the same section more than once. It sees all sections even if workers review only a subset. The splitter uses a conservative upper bound of one token per UTF-8 byte and reserves space for instructions, the assignment and output. It prefers line breaks and preserves Unicode code points. With 512 output tokens each section holds up to 56,000 bytes. This can leave unused worker capacity.

The client and adapter no longer impose a fixed task character count. Each encoded request, including internal prompts, must fit the gateway's 8 MiB limit. Leave room for JSON escaping and the synthesis reports. Token limits and the gateway timeout still apply. Large uncached tasks may time out well before the model window fills.

## Serve the swarm through Bifrost

After setting up the pair, run the following from the checkout as the serving account on an image with swarm routing support. Activation restarts Bifrost once and interrupts gateway requests. The router and engines keep running.

```sh
python3 -I workloads/swarm/install_api.py --activate
systemctl --user is-active ai-box-swarm.service
```

The [installer](install_api.py) backs up existing inputs under `~/.config/ai-box/backups/`, installs the Python adapter and its independent user unit, and adds `"swarm": true` to `~/.config/ai-box/bifrost-backend.json`. The generated provider uses authenticated loopback at `127.0.0.1:9071`. Keep the generated `bifrost/swarm-key` and `bifrost/swarm-client-key` on the host. Only the two underlying models are in llama-swap. The internal virtual key can call those two models through Bifrost. Existing clients use their general Bifrost key.

Select `local-swarm/nemochonk-swarm` on `POST /v1/chat/completions`. Try the [streaming example](../../examples/requests/swarm.json) with the [client helper](../../examples/README.md#try-the-endpoints) or [Pi](../../examples/README.md#connect-pi). Direct `local-chat/nemochonk-nano-95b-a7b-preview` requests bypass orchestration.

One active swarm API request is admitted at a time. Concurrent requests receive HTTP 429. Generation uses fixed greedy settings. The final answer accepts `max_tokens` or `max_completion_tokens`, capped at 2,048. The adapter has a 580-second deadline within Bifrost's 600-second timeout. API usage describes the last coordinator call. Independent worker costs are excluded.

To remove the route, remove the top-level `swarm` setting and restart Bifrost. Then run `systemctl --user disable --now ai-box-swarm.service`. Keep the pair for direct use or restore its previous settings separately.

## Client tools and adaptive delegation

The [coordinator](coordinator.py) supports text Chat Completions with OpenAI function definitions, JSON argument objects, streaming and multiple tool calls. [Oh My Pi setup](../../examples/README.md#connect-oh-my-pi) includes a client check. The [request example](../../examples/requests/swarm-tool.json) explicitly selects a function.

| Tool choice | Behavior |
| --- | --- |
| Omitted or `auto` | NemoChonk can answer, request a supplied client function or privately delegate a batch. |
| `none` | No client functions or internal delegation for that request. |
| `required` | A supplied client function must be called. |
| Named function | Only the selected client function may be called. |

The adapter accepts only client calls matching the offered names and choice. It checks JSON object syntax and call IDs. The client must validate arguments against its schema and permissions before executing anything. With `parallel_tool_calls: false`, the coordinator may issue at most one function call. For streams the adapter assembles the upstream argument fragments before emitting a complete indexed tool delta per function. The turn ends with `finish_reason: tool_calls`. Return exactly one result for each ID, including failures. Replay the conversation and tool history on subsequent requests. The adapter reorders out-of-order results by call ID for Strata. Images and structured response formats are unsupported.

The private function name `ai_box_delegate` is reserved. It accepts text assignments and source section numbers only. Worker prompts have no tool schemas or execution channel. The coordinator treats worker reports as untrusted input and can request a client tool after synthesis. A call ID from that turn tells the adapter to skip repeat delegation until the next user message. This is a stateless hint. Clients that rewrite IDs or insert extra user turns can trigger another batch.

The coordinator may choose zero workers. For a batch, the service caps assignments at the installed slot count and ten short requests. A conservative estimate using the largest section and per-worker overhead reduces the ceiling to six at full context. Each worker gets up to 512 output tokens. This estimate uses the earlier paired measurements. It does not reserve memory or account for independent GPU work. Restart the swarm after changing slots.

## Verify long context

Run `python3 -I workloads/swarm/verify_context.py` from the checkout as the serving account on an idle appliance. It sends plain and streaming requests with synthetic labels at the beginning, middle and end. The larger test checks that the final coordinator prompt exceeded one Qwen4 window. Allow several minutes. It reports timing, usage and recall without printing model output.

## Measure the paired route

```sh
for workers in 1 3 10; do
  python3 -I workloads/swarm/benchmark.py --workers "$workers"
done
python3 -I workloads/swarm/benchmark.py --workers 10 --active-coordinator
```

Use the default ten-slot setup for this sweep. The coordinator stays loaded in all runs. The final run also generates on Strata during the synchronized Qwen4 streams. When delegation is selected, the coordinator waits for the workers before synthesis. See [measurements and limitations](../../../ucore-strix-halo-ai-docs/knowledge/operations/llama-swap.md#nemochonk-and-qwen4-swarm).

## Inspect engine disk writes and swap

While both engines are resident, run the following as the serving account before and after a workload.

```sh
python3 -I workloads/swarm/io_report.py
```

Compare the same PIDs across samples. The report reads the main engine processes' storage counters, the separate Podman monitors' counters, cgroup swap limits and peaks, host swap devices and engine mounts. A host with zram can show swap activity in RAM. Check `backing_dev` and `bd_stat` for any zram disk backing or writeback. Other host processes and container management can still write files.

The live test found zero storage writes by either engine, zero cgroup swap usage and no disk backing for zram. The model mounts and root filesystems were read-only. Temporary directories used tmpfs. Gufo uses a RAM prompt cache and can save warnings and failure diagnostics on the host. Strata disables container logging. The report does not load a model or modify its settings.
