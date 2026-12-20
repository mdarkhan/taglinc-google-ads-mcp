# Releasing (maintainers)

Publishing is automated by `.github/workflows/release.yml`, but nothing is published without
the one-time setup below and a manual approval on each release.

## One-time setup (repository owner)

1. **PyPI trusted publisher.** On <https://pypi.org/manage/account/publishing/>, add a
   *pending publisher*:
   - project `taglinc-google-ads-mcp`
   - owner `mdarkhan`
   - repository `taglinc-google-ads-mcp`
   - workflow `release.yml`
   - environment `pypi`

   Do the same on <https://test.pypi.org> with environment `testpypi`.
2. **GitHub environments.** In the repository settings, create `pypi` and `testpypi` and add
   yourself as a required reviewer. Every publish then waits for your approval.
3. **MCP Registry.** No account setup is needed. `mcp-publisher` signs in with the workflow's
   GitHub OIDC identity, which owns the `io.github.mdarkhan/*` namespace.
4. **Repository security settings:** enable private vulnerability reporting, secret scanning
   with push protection, and Dependabot alerts. Protect `main` so pull requests and green CI
   are required.

## Each release

1. Update the version (no `.dev` suffix) in all of these places:
   - `src/taglinc_google_ads_mcp/__init__.py`
   - `server.json` (both version fields)
   - `mcpb/manifest.json`
   - the default version in `scripts/install.sh` and `scripts/install.ps1`
2. Move the `Unreleased` CHANGELOG entries under `## [X.Y.Z] - YYYY-MM-DD`.
3. Merge to `main`, then tag and push. A release candidate tag such as `vX.Y.Zrc1` publishes to
   TestPyPI only.

   ```bash
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```

4. The workflow:
   1. Verifies that the tag, package, `server.json`, manifest, install scripts and changelog all agree.
   2. Runs the tests and builds the wheel, sdist and `.mcpb`.
   3. Writes `SHA256SUMS` and build-provenance attestations.
   4. Creates a **draft** GitHub release.
5. Approve the `pypi` environment. After PyPI succeeds, the MCP Registry entry is published.
6. Check the draft release notes, then publish the GitHub release.

## Before tagging, also

- Repeat the live checks on the owner's machine (there is no automated live suite):
  `doctor --online` and the read/analyze tools on a real account, then the write tools **only
  in a Google Ads test account** (see [Test accounts](oauth-setup.md#test-accounts-for-trying-write-tools)
  and Test 10 in the compatibility matrix).
- Update `docs/compatibility-matrix.md` with any newly verified clients.
