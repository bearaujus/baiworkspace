# Contributing

Keep framework behavior generic and examples synthetic. Do not include personal
workspace data, company-specific policies, service URLs, identities or credentials.
The runtime uses Python 3.11+ standard library; age is the external backup backend.

Run `python3 -B -m unittest discover -s tests -v` (Windows: `py -3`). Tests use
temporary workspaces, dummy secrets and local subprocesses. They never contact
external services. If age and age-keygen are available, the encrypted recovery
test uses temporary generated test keys without printing them. That test validates
the real age format; passphrase prompts require a separate interactive smoke test.

A workspace schema change advances one integer version and ships an explicit
upgrader from the immediate predecessor. Ordinary commands serve only the current
schema. Exercise interruption, retry and preservation of existing revisions.
Keep agent adapters thin and the shared instructions concise. Validate manifest examples and documentation links.

Review changes from both perspectives:

- Human: Can a new user start with one request, enter missing keys privately, find
  unfinished work and restore a backup without learning the internal layout?
- Agent: Can a fresh session find related repos, current evidence and reusable tools
  without reading private data or mistaking old approvals for new authorization?

The CI matrix exercises macOS, Linux and Windows. Manual acceptance should also
verify hidden input and age passphrase prompts in real terminals, then start a
fresh session in each claimed agent integration and check that it reads AGENTS.md.
Record unavailable platforms/agents as unverified rather than claiming a live pass.

## Versioning and release tags

Stable releases use annotated Git tags named `vMAJOR.MINOR.PATCH`. The numeric
version lives in `bai/__init__.py` and is printed by `bai.py --version`. Choose
the highest applicable bump across the changes since the last release in that
line. The compatibility contract covers the documented CLI, JSON output and
workspace data formats. [Semantic Versioning](https://semver.org/spec/v2.0.0.html)

| Bump | When to use it | Example |
| --- | --- | --- |
| Major | An incompatible interface or storage change. Advance the workspace schema by one and ship an explicit upgrade from the preceding major. | `v1.4.2` -> `v2.0.0` |
| Minor | A backward-compatible feature that works with existing workspaces in this major. | `v2.0.3` -> `v2.1.0` |
| Patch | A backward-compatible fix within the current feature set. | `v2.1.0` -> `v2.1.1` |

The release major equals the workspace schema. Minor and patch releases keep that
schema. For a major release, verify that the new CLI requires the explicit
upgrade on a disposable workspace created by the preceding release. Check the
preserved records and rerun the upgrade to verify it is safe to repeat.

### Publishing a tag

1. Confirm that the current request authorizes release publication. Fetch the
   destination repository's tags and default branch. Select the version, update
   the CLI version and upgrade documentation in the PR, then run the tests.
2. Verify CI on the reviewed PR head. After the authorized merge, fetch the
   default branch and identify the exact merged commit. Check that the merged
   tree reports the planned version. Tags for the initial baseline may point
   to its separately tested release commit in the merged history.
3. Set `tag` to the full release name and `release_commit` to the verified
   commit ID. Use the following commands with the verified destination remote.
   The final line of output for `refs/tags/...^{}` must identify that commit.

   ```sh
   git merge-base --is-ancestor "$release_commit" origin/main
   git tag -a "$tag" "$release_commit" -m "Release $tag"
   git push origin "refs/tags/$tag"
   git ls-remote --tags origin "refs/tags/$tag" "refs/tags/$tag^{}"
   ```

Published tags are immutable. If a tag already exists, verify its target and
annotation before retrying. An existing tag on a different commit requires
reconciling the release number. Publish corrections under a new version.
[Git annotated tags](https://git-scm.com/docs/git-tag)
