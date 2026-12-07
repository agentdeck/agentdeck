# TypeSafe structured decisions

Install the optional adapter with `pip install "agentdeck-ai[typesafe]"` and set
`TYPESAFE_API_KEY` through your normal secret-management mechanism.

```python
from agentdeck import TypeSafePlayer, TypeSafeChoiceController

player = TypeSafePlayer(
    name="Decision model",
    model="your-explicit-model-id",
    instructions="Use the game rules and the visible observation to choose an action.",
    controller=TypeSafeChoiceController(),
    max_retries=1,
    timeout=15.0,
)
# Pass player to deck.play(...), and close the client after its final use.
```

Player instructions and selected messages are distinct fields in the native
request state. The controller asks a structured Choice question over 2–255 static
Game actions. Its optional `criteria` mapping must cover exactly those actions;
question instructions can express a noncompetitive task's objective. Games with
separate targets or dynamic `ChoiceGame` contracts need a different controller.

The native JSON, selected action, probabilities, confidence, model, request ID,
and reported usage are retained in the Record. Missing usage and uncatalogued
costs remain unknown. Confidence and choice probabilities do not measure the
probability of winning; neither changes or resamples the selected action.

The readiness handshake is a real Choice (`OK`/`NOT_READY`). Conclusions record
the result without generated text. Temperature, token limits, and conclusion
templates are unsupported. SDK retries are disabled so AgentDeck records each
attempt. Parsing and custody failures never request another inference.

Cloning preserves instructions and templates and creates a separate client.
`prompt=` remains a compatibility alias for `instructions=`. See the
[integration contract](../specs/SPEC-TYPESAFE.md) for the complete behavior.
