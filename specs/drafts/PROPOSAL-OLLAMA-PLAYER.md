# Proposed amendment for a local Ollama Player

**Status** Incorporated 2026-11-01 in SPEC-LLM v1.9.0 and SPEC-RUNTIME v1.1.0 after review of draft 97971e3. The canonical specs govern behavior.

**Audience** Game and Assembly authors, provider maintainers and runtime packagers.

**Coverage** [SPEC-LLM](../SPEC-LLM.md) §§4–5, [SPEC-RUNTIME](../SPEC-RUNTIME.md) §§2, 4 and 8. Accounting and call custody follow [SPEC-PRICING](../SPEC-PRICING.md) and [SPEC-PROVIDER-CALL-CUSTODY](../SPEC-PROVIDER-CALL-CUSTODY.md).

## Caller and scope

A caller with a running Ollama daemon and an installed text model can use it as a regular AgentDeck Player in any compatible Game. The caller supplies the model tag and Controller. The class is exported by `agentdeck` and `agentdeck.players`. This example targets the proposed Workbench candidate with its `ollama` extra installed (`pip install '.[ollama]'` from the candidate checkout, distribution name `agentdeck-ai`).

```python
from agentdeck import ActionOnlyController, OllamaPlayer

player = OllamaPlayer("Llama3.2-3B-AO", model="llama3.2:3b", controller=ActionOnlyController())
```

The v1 transport is synchronous text chat through the official `ollama` Python SDK. The server and weights are provisioned independently. Construction, clone, Assembly preparation, installation and replay must not start a daemon, pull weights or run inference. A clone retains the declared settings and obtains a fresh client under the existing LLMPlayer contract.

## Contract changes

1. **Endpoint and credentials.** Extend SPEC-LLM CC1 and SPEC-RUNTIME §2 to allow a credential-free provider when its declared transport supports it. This Player defaults to `http://127.0.0.1:11434` and accepts an explicit loopback HTTP `host` with an alternate port. The effective endpoint is inspectable. The caller may set a positive finite transport inactivity timeout in seconds with `timeout` (default 120). Reject off-host endpoints, URL credentials and explicit API keys. Ambient endpoint, credential, proxy and redirect settings must not silently change the recipient or attach credentials. A loopback connection identifies the daemon contacted. The operator controls that daemon's inference backend. The acceptance run uses verified local weights.
2. **Input.** Handshake, gameplay and enabled Conclusion use the shared LLMPlayer lifecycle, Controller, history selection and bounded retry policy. Send the explicit model and `stream=False` to `Client.chat`. Transport `instructions` as the first native system message when supplied, preserving an explicit empty string. Omit it when absent. Keep selected messages in order and leave the original history intact. Serialize `temperature` and `max_tokens` as native `options.temperature` and `options.num_predict`. Use the base temperature default of 1.0, preserve an explicit zero and omit either native option when the caller supplies `None`. The only additional v1 settings are `host` and `timeout`. Reject provider-specific keywords and raw overrides such as `messages`, `stream` and `options` before client creation or, if the configuration was modified later, before dispatch. Core Game code and Player templates require no Ollama branches.
3. **Response and attempts.** Capture the exact bounded SDK request, then the returned response through the existing journal. Only `message.content` is eligible as the Controller's answer. Preserve returned thinking separately under existing bounded response capture and retain the returned model, native completion flag (`done`) and stop reason (`done_reason`) separately when available. Missing `done` remains unknown. With usable content, true or absent `done` permits projection, including a length cutoff. Explicit `done=False` is a returned projection failure: preserve partial content and usage, apply no action and issue no automatic inference retry. Blank or missing content follows the same failure path. Missing usable text preserves the observed provider return even if projecting an answer fails. A stopped daemon, missing model, unavailable SDK and a returned response that fails projection must be distinguishable. Missing SDK errors point to the install extra. A missing model does not trigger a pull or fallback.
4. **Usage and cost.** Identify the provider as `ollama`. Project native `prompt_eval_count` and `eval_count` as input and output tokens. Preserve only returned native usage fields in the provider usage payload, distinguishing zero from missing counts. Sum a total only when both counts are available. Ollama's durations and thinking text do not establish a reasoning token count. Use the existing nullable accounting contract. Absent an applicable tariff and its required quantities, the complete cost is unknown. Do not substitute a cloud provider's tariff for a local model of the same name.
5. **Distribution.** Add an optional `ollama` extra and include the SDK in the aggregate provider dependencies and new candidate portable runtime locks/import checks. Base package import and unrelated Players remain usable without this optional SDK. The Workbench documentation must distinguish the new candidate from already released packages, plugin pins and portable runtimes.

## Acceptance before claiming support

- Run the normal Player and Assembly paths against the installed official SDK with a controlled transport. Compare the SDK request to the journal, including the three phases, history and `no_history`, instructions absent/empty/present, native option omission and clone behavior. Verify that the local request carries no credentials and that redirects, proxy settings and ambient host selection cannot reroute it.
- Exercise a stopped daemon, missing model, bounded retry, response without usable text and returned thinking. Check zero, missing and positive counters through Record, replay and Debug. Compare ambiguous and returned attempts in custody. Verify no extra calls during replay, export or projection failure.
- Run the offline suite, check wheel and sdist installs with and without the extra, verify all candidate lock targets and run the packaged SDK against the synthetic chat server through the local platform's candidate runtime. Distinguish target lock checks from native operating-system validation.
- Run one short acceptance Match with a local model identified by installed tag and manifest digest, and a controlled opponent. Allow at most three actual inference calls in total, covering Handshake, one decision and enabled Conclusion, with `max_retries=0`, a 128-token output cap per call and a five-minute wall-clock limit on the run. Record the SDK and daemon versions and terminate through the Game rules. Local model inspection is a separate read-only operation. Check observed requests and returned counters against the Record and exported Debug. A failure at a particular phase remains an observed failure and cannot establish a pass for a phase that never ran.

The official SDK and native fields are documented in the [Ollama Python client](https://github.com/ollama/ollama-python), [Chat API](https://docs.ollama.com/api/chat) and [authentication guide](https://docs.ollama.com/api/authentication).
