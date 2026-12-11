# Upgrade baiworkspace

“I saw baiworkspace has a new version. Can you upgrade it?” authorizes a
local framework update and any explicit workspace upgrades needed to reach
the requested release. “Is there a new version?” asks for a read-only check.
Use the same procedure when the user names a target tag.

1. Resolve the live workspace root. Read its installed CLI version and the
   `schema_version` field in `.bai/workspace.json`. Check the working tree,
   active writers and the destination remote. Preserve local edits and open
   tasks. If an earlier conversion was interrupted, resume with the release
   for that step.
2. List the remote release tags (`git ls-remote --tags --refs origin`). For
   “latest”, use the highest stable `vMAJOR.MINOR.PATCH` by numeric version.
   For a named version, use that tag. If already current, report it. A requested downgrade uses the matching
   release and backup restore procedure. A minor
   or patch update within the installed schema only needs the framework update.
3. For a major upgrade, select the newest stable tag in each intervening major
   and end at the requested tag. For schema 1 going to 5, the release majors
   are 2, 3, 4 and 5 in order. If an intermediate major has no published tag,
   report the missing step. Before conversion, wait for active workspace writers to finish and
   back up with the installed release. The user runs an encrypted backup in
   their terminal and enters the passphrase there.
4. Fetch the selected annotated tags from the verified remote. Compare each
   local tag’s commit ID with the remote tag’s peeled commit ID. Check out each
   in sequence and verify the CLI version. Run `upgrade` for each schema change
   against the **same workspace root**. Advance only after the command succeeds
   and `status` reads the workspace at the expected schema. A release checkout
   in a separate directory can target the original data with
   `python3 /path/to/release/bai.py --root /path/to/workspace upgrade`.
5. Finish with the live framework on the target release. Check the installed
   version, stored schema and an existing handoff through `status` or `context`.
   Report the starting and ending tags, conversions performed and any remaining
   blocker. A failed conversion resumes with the same release.

The following example upgrades a clean schema 1 clone after its backup completes.

```sh
git fetch origin tag v2.0.0
git switch --detach v2.0.0
python3 bai.py --version
python3 bai.py upgrade
python3 bai.py status
```

On Windows use `py -3`. An existing workspace must be opened at its own root.
A fresh `init` in a separate clone creates a new workspace.

For passphrase entry and restore details, see [backup and recovery](backup.md).
