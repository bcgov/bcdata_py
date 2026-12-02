# Release checklist

- run tests: `uv run pytest` (the bc2pg and CLI tests need a PostGIS database, see
  `BCDATA_TEST_DATABASE_URL` under Development and testing in the README)
- confirm dependencies/classifiers in `pyproject.toml` are current
- run `uv lock` to update `uv.lock`
- commit changes on dev branch, create pr, merge pr to main
- switch to main branch locally, pull latest, then create and push the tag. The tag must
  start with `v` (eg `v0.19.0`) for the release workflow to run, and must be pushed by name
  (a plain `git push` does not push tags):

		git checkout main
		git pull
		git tag -a v<version> -m v<version>
		git push origin v<version>

Pushing the tag runs `.github/workflows/release.yml`, which builds the package, publishes it
to PyPI and creates the GitHub release (with notes generated from the merged pull requests,
grouped by label - see `.github/release.yml`).

- approve the publish: the `pypi` environment requires a reviewer's approval and has a
  15 minute wait timer, so the "Publish to PyPI" job waits until both are done. Approve it
  from the workflow run in the Actions tab (Review deployments), or cancel the run there to
  stop the release

- once the workflow has finished, optionally add a summary above the generated notes:

		gh release view v<version> --json body --jq .body > generated.md
		cat summary.md generated.md > notes.md
		gh release edit v<version> --notes-file notes.md
