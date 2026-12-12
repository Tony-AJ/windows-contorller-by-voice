# ADR-0008: Agent loop: ask, verify, retry budget, plan confirmation

Status: accepted (2026-12-12)

## Context

Phase 1's loop let the model call tools until it answered. Multi-step requests exposed four gaps:
- The model guessed when a request was ambiguous ("set it to 50").
- It reported success that never happened.
- It retried a broken call until the step limit.
- It asked the user once for every risky step.
References to earlier turns ("close it") also failed, because history held only the reply text.

## Decision

- **ASK**: a final reply that ends with a question has stop_reason `asked`. In voice mode Jarvis then listens for 8 s
  without the wake word. There is no separate ASK action: the model already writes questions, so only the ending changes.
- **Verify after act**: `Tool.verify(args, result)` checks the machine after a successful run. It is implemented for
  create_folder, move_path, delete_path and volume. A failed check turns the call into a failure (`verify_failed`), and
  the model sees "Verification failed: ...". A check that crashes is logged and does not hide the action.
- **Retry budget** (`Limits.max_failures`, 3): failures the model caused and could fix count toward it: bad arguments,
  unknown tools, tool errors, failed checks, and repeating a failed call unchanged. The user saying no and policy denials
  are final answers, so they don't count. When the budget runs out, the model gets no tools and must say what failed and
  why (stop_reason `abstained`). This is the RLM project's INSUFFICIENT EVIDENCE in a spoken form.
- **Plan confirmation**: two or more calls that need confirmation in the same step are described together and confirmed
  once. A "no" refuses all of them.
- **Conversation context**: after each turn the session adds a system note listing the tools used and their results.
  Notes stay out of the reply text, so they are never spoken. History is cut only at user turns.
- **Argument repair**: `coerce_args` fixes unambiguous type slips that weaker models make ("25" to 25, "true" to true,
  null for an optional argument, empty argument names) before validation. Anything else is still rejected.
- **Eval realism**: the dry run fails when an input path doesn't exist, as the real tool would. Named fixture files
  count as present. Multi-turn tasks, per-call checks, a confirmation count and a tool-calls-versus-optimal ratio were
  added to the runner.

## Consequences

- Phase 4 suite 19/20 on gpt-oss-20b. The remaining miss is two deletes issued in separate steps, which are confirmed
  twice; that is safe, but one question would be better. A planning pre-pass could fix it if it keeps happening.
- Ambiguity is still the model's call: the 20b model sometimes guesses "volume" for "set it to 50".
- Verification covers only state that can be read cheaply. App launch is not verified, since window titles vary too
  much to check reliably.
