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

Pushing the tag publishes the release to PyPI and creates the GitHub release (with notes
generated from the merged pull requests) via `.github/workflows/release.yml`.

- once the workflow has finished, optionally add a summary above the generated notes:

		gh release view v<version> --json body --jq .body > generated.md
		cat summary.md generated.md > notes.md
		gh release edit v<version> --notes-file notes.md
