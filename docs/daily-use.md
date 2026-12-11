# Daily use

Start an agent in the clone and describe what you need. The agent reads the shared
instructions and initializes `.bai/` when writes are allowed. It does not need your
entire repo catalogue before helping with the first task.

| You say | Expected agent behavior |
| --- | --- |
| Hello | Brief readiness and current task status; no automatic execution |
| I work in this repo | Register its path, inspect local instructions and create a brief |
| Here is how the service works | Record a sourced explanation and update connected system maps |
| Investigate this failure | Retrieve relevant evidence and tools, then verify current state |
| Use only these rows | Replace the current scope and preserve the correction before proceeding |
| Continue yesterday's work | Find the correct handoff; check current files and authority |
| How far did you get? | Explain the current result and next step; continue authorized work |
| Stop for now | Preserve the current handoff and stop execution |
| Review what you remember | Reconcile stale, overlapping and superseded memories |
| Back up my workspace | Provide the terminal command; the user enters the encryption passphrase |

## Human responsibilities

Explain intent and correct assumptions. Supply repository locations when they
cannot be discovered from the registry. Enter credentials in your own terminal.
Review concrete consequential changes. Keep backups somewhere recoverable if
this machine fails, with the passphrase stored separately.

## Agent responsibilities

Retrieve before exploring; reuse before scripting; verify before claiming success.
Keep explanations concise and continue work already authorized. A saved credential
or past approval does not authorize a new external operation. Respect the host
agent's actual filesystem and network permissions, including access to sibling repos.

Do not turn every small question into a task. Record meaningful work with a dated
ID and maintain it across follow-ups. Multiple tasks may be active; there is no
single global task slot. Use a non-secret patch file under `.bai/artifacts/` to
update record fields. CLI revision checks protect against concurrent stale updates.

```sh
python3 bai.py task new 2026-11-10-service-failure --title "Investigate service failure"
python3 bai.py task show 2026-11-10-service-failure --json
python3 bai.py task update 2026-11-10-service-failure --file .bai/artifacts/handoff.json --expected-revision 1
python3 bai.py checkpoint 2026-11-10-service-failure --expected-revision 2
```

A handoff patch might be:

```json
{
  "scope": "Inspect the failed import and prepare a local fix; no deployment.",
  "summary": "Input parser fix prepared and verified against synthetic records.",
  "status": "complete",
  "verification": "Targeted parser regression tests passed; production unverified.",
  "deployment": "Not deployed.",
  "reuse_decision": "Used existing csv-summary to confirm the input shape.",
  "tools": ["csv-summary"],
  "next_step": "User reviews the patch before deployment."
}
```

Edit the matching Markdown narrative with the evidence and decision rationale.
Read the narrative and handoff before checkpointing. Completion means the requested
outcome was reached; it does not imply deployment. Store input snapshots and
verification artifacts in `.bai/artifacts/`, with explicit source references.

## Interrupted work and partial outcomes

Start with a brief for the user's request. A repository hint can narrow the
search. A named topic follows its task and repository bindings across checkouts.
Use `--topic` to select that topic directly.

```sh
python3 bai.py context --query "Can we pick up the damaged import?" --json
python3 bai.py context --topic document-import --json
python3 bai.py context --query "What’s waiting on me?" --json
```

The brief defaults to 4,000 characters. `--limit` caps the total result rows and
`--budget` accepts a character budget of at least 2,000. Check `omitted`,
`truncated` and `warning_count` and follow the cited records when details are
needed. Reuse a complete brief for follow-up questions about recorded status,
verification and ownership. Repository IDs identify the checkouts. `topic show
<id>` provides the full repository roles and saved requirement references when
the brief omits them. Review any requirement marked `review_needed` before
relying on it.

Waiting queries retain separate open outcomes even when the tasks are linked.
When the brief omits open candidates, `resume.omitted_candidates` gives their count.
Recorded user actions appear first, followed by external waits and waits whose
owner is unknown. The task's `waiting_on` field supplies the owner. Use
`unknown` until responsibility is established. Read each relevant next step,
scope, completion condition and verification before resuming. When a continuation reports
`resume.needs_choice`, confirm which outcome the user wants to pick up.
Use `status` to see the full list when the brief omits candidates.

A question about one blocker returns the matching waits. An empty result means
the brief found no matching wait. A general question about waiting work covers
the full inventory. For a how-to or a prior decision, ask in your own words.
Follow the cited current procedure or preference and check its review status.
If `guidance.needs_choice` is true, use the listed repository or narrative
to identify the applicable rule. An equally strong task match outside a topic
remains available until the subject is clear.

### After a correction

Suppose a user confirms the three catalog entries to publish and later corrects
the caption format. Update the same task's current scope and its linked style
preference. Record the earlier format in the narrative's history. A fresh
session should be able to recover the following details.

- **Scope** uses the corrected captions for Red, Blue and Green. The user
  confirmed the same three entries for this batch.
- **Verification** records that all three captions passed local checks. The
  publisher's readback verified the corrected captions for Red and Blue.
- **Deployment** records accepted receipts for Red and Blue. Green has only
  a local draft. No publish request was sent for it.
- **Next step** is to check Green for an existing receipt, then publish it if
  still outstanding and authorized. Completion requires reading back its caption.

Reuse a settled decision within the active task. Recheck current state and
authority before a later external action. If the requested result is visual,
record what was confirmed in the client as well as what the API returned.

Keep successful, failed, unsubmitted and uncertain operations distinct. A timeout
can happen after a server accepted a request. Tools should supply a read-back or
reconciliation procedure; agents should not retry external writes blindly. The
runner cannot roll back remote work or prove that remote cancellation succeeded.

`doctor` and `memory review` are read-only. Do not run repair, initialization or
checkpoint commands in plan/read-only sessions. Report what remains to capture.

## Backups and upgrades

Framework 0.3.0 uses **workspace schema 2**. Run `python3 bai.py --version`
to see the release and the schema it serves. A fresh clone starts at its
current schema with `init`. Framework 0.2.x uses schema 1. In 0.3.0,
`context` always returns the bounded brief. Remove the former `context --brief`
flag from callers. Use `task show`, `memory show` or `topic show` for the
complete selected record.

For an existing workspace, stop its writers and back it up with the installed
release. Check out the release for the **next workspace schema** in the same
clone. Run the following commands there:

```sh
python3 bai.py --version
python3 bai.py upgrade
python3 bai.py status
```

On Windows use `py -3`. If using a separate release clone, point every command
at the original workspace with `--root /path/to/workspace` before the subcommand.
Each release converts exactly one schema step. For example, going from schema
1 to 5 requires running the schema 2 release's upgrade, then repeating with the
schema 3, 4 and 5 releases in order. Updates within one schema can run directly.
Normal commands on an incompatible workspace report the required step.

The schema 2 upgrade converts task, memory and topic metadata under the workspace
write lock. Existing revisions are archived and the new revisions retain their
timestamps. Narratives, evidence, historical snapshots, credentials, custom tools
and repository paths stay in place. An ungrouped task gets `topic: null`. An
unrecorded completion condition stays empty and an unrecorded blocker owner
becomes `unknown`. Existing review fingerprints carry forward only where their
metadata still matches.

If an upgrade is interrupted, rerun the same release's `upgrade` command after
the writer has stopped. For a stale lock, use the recovery instructions under
[connected memory](memory.md). Repeating a completed upgrade reports the current
schema. See [backup and restore](backup.md) for encrypted recovery.
